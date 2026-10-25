# harness/agents/dev_tools.py
# Purpose: The developer tools an agent with the Run tests, Search code or Read git history capability holds: structured test runs, code search, git history.
# Used by: harness.agents.roles (tool_specs, for an agent with one of these capabilities), the SDK tool
#   registry (register_tool, at import).
#
# run_tests runs the repository's test command (the run's configured one, else the one the
# repository's contents name: harness.decide.environment.detect_test_command), or a subset of
# its tests, as one confined process tree (harness.runtime.untrusted, kind TESTS, with the
# agent's own read scope), bounded in time and output and stopped on an interrupt. It reads
# the result from a JUnit report where the runner writes one (pytest, node --test), else from
# the runner's output. It is the agent's own run: Haskap's checks run the tests again on the
# candidate the agent submits, and nothing here is evidence for them.
# code_search runs code_search_worker as its own confined process (no network, writes
# nothing, the agent's read scope), bounded in time, files and matches.
# git_history runs a closed set of read-only git commands (log, blame, show) in the agent's
# own copy, confined with no writable place, on commits in its HEAD's history only.
# The search and the history skip and refuse paths the gate's secret_paths name.

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from openhands.sdk.tool import (
    Action,
    Observation,
    Tool,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from pydantic import Field

from harness.runtime.tool_paths import in_copy

TEST_TOOL, SEARCH_TOOL, GIT_TOOL = ("HaskapTestRunTool", "HaskapCodeSearchTool",
                                    "HaskapGitHistoryTool")
REGISTRY = (TEST_TOOL, SEARCH_TOOL, GIT_TOOL)
TEST_NAME, SEARCH_NAME, GIT_NAME = "run_tests", "code_search", "git_history"
# The command when neither the run nor the repository names one (a Python repository).
DEFAULT_TEST_COMMAND = "python -m pytest -q"
# At most this many calls of each tool in one agent call.
MAX_CALLS = {TEST_TOOL: 40, SEARCH_TOOL: 300, GIT_TOOL: 300}
TEST_TIMEOUT, MAX_TEST_TIMEOUT = 600, 1800
# What a test run keeps of its output (characters) and shows of it (lines).
KEEP_OUTPUT, TAIL_LINES = 200_000, 40
MAX_FAILURES, TRACE_LINES = 30, 12
SEARCH_TIMEOUT, MAX_RESULTS = 30, 200
GIT_TIMEOUT, MAX_LOG, MAX_TEXT = 60, 100, 40_000
WORKER = Path(__file__).with_name("code_search_worker.py")

_SHELL_SYNTAX = re.compile(r"[;&|<>`$()\n\\]")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REV = re.compile(r"^(?:[0-9a-fA-F]{4,40}|HEAD)(?:~\d{1,4}|\^\d?)*$")


# One agent's place: its workspace, the places it may write, its scratch folder, the test
# command, the secret path patterns, and its read scope (taken once, when the tool is made,
# as the terminal's: harness.agents.confined_tools.read_scope).
class Place:
    # Inputs: secret are the gate's secret_paths globs (default: GateConfig's).
    def __init__(self, workspace: str | Path, *, writable: Sequence[str | Path] = (),
                 scratch: str | Path = "", command: str = "",
                 secret: Sequence[str] | None = None):
        from harness.agents.confined_tools import read_scope
        from harness.config import GateConfig

        self.workspace = Path(workspace).resolve()
        self.writable = [Path(p) for p in writable]
        self.scratch = Path(scratch) if scratch else Path(tempfile.mkdtemp(prefix="haskap-dev-"))
        self.command = (command or "").strip()
        self.secret = tuple(secret if secret is not None else GateConfig().secret_paths)
        self.scope = read_scope([self.workspace, *self.writable])

    # Returns: Whether the agent may change its workspace (its terminal may).
    def writes_workspace(self) -> bool:
        return any(os.path.realpath(p) == str(self.workspace) for p in self.writable)

    # Returns: The path rel names (relative to the workspace, or absolute inside it) as a
    #   normalised relative path, or a refusal sentence starting with "!": outside the
    #   workspace (harness.runtime.tool_paths.in_copy), read as an option, or a secret path.
    def rel(self, rel: str, what: str = "path") -> str:
        p = in_copy(self.workspace, rel, what=f"The {what}")
        if p.startswith("!"):
            return p
        if p.startswith("-"):
            return f"!The {what} {p!r} starts with \"-\"; name a path that does not."
        if p and self.secret_path(p):
            return f"!{p} may hold credentials, so no tool shows it."
        return p

    # Returns: Whether rel matches one of the secret path patterns.
    def secret_path(self, rel: str) -> bool:
        from harness.decide.gate import denylisted_paths

        return bool(denylisted_paths([rel], self.secret))

    # Returns: A new folder in the scratch folder for one call's files.
    def out_dir(self, what: str) -> Path:
        base = self.scratch / "dev-tools"
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=f"{what}-", dir=base))


# ------------------------------------------------------------------ run_tests

# Returns: The test command for place: the run's configured one, else the one the
#   repository's contents name, else DEFAULT_TEST_COMMAND for a Python or empty one; "" when
#   none can be found.
def test_command(place: Place) -> str:
    if place.command:
        return place.command
    from harness.decide.environment import detect_test_command

    return str(detect_test_command(place.workspace, DEFAULT_TEST_COMMAND).get("command") or "")


# Returns: The runner command names: "pytest", "node" (node --test), "npm-node" (npm test
#   whose script runs node --test), "npm", "go", "cargo" or "other" (also any command with
#   shell syntax, which is run whole as written).
def runner_of(command: str, workspace: Path) -> str:
    if _SHELL_SYNTAX.search(command):
        return "other"
    try:
        words = shlex.split(command)
    except ValueError:
        return "other"
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return "other"
    head = os.path.basename(words[0])
    if head in ("pytest", "py.test") or (head.startswith("python") and words[1:3] == ["-m", "pytest"]):
        return "pytest"
    if head == "node" and "--test" in words:
        return "node"
    if head == "npm" and (words[1:2] in (["test"], ["t"]) or words[1:3] == ["run", "test"]):
        try:
            script = str((json.loads((workspace / "package.json").read_text())
                          .get("scripts") or {}).get("test") or "")
        except (OSError, ValueError, AttributeError):
            script = ""
        return "npm-node" if re.search(r"(?:^|\s)node\s(?:[^;&|]*\s)?--test\b", script) else "npm"
    if head == "go" and words[1:2] == ["test"]:
        return "go"
    if head == "cargo" and words[1:2] == ["test"]:
        return "cargo"
    return "other"


# Returns: (the shell command to run, the JUnit report path or None) for runner, or a refusal
#   sentence starting with "!" when a subset or keyword was asked of a runner that takes none.
def build_command(command: str, runner: str, tests: Sequence[str], keyword: str,
                  out: Path) -> tuple[str, Path | None]:
    junit = out / "junit.xml"
    if (tests or keyword) and runner not in ("pytest", "node", "npm-node"):
        return (f"!This repository's test command ({command}) takes no list of tests through "
                "this tool. Run it whole, or use your terminal."), None
    if keyword and runner != "pytest":
        return "!keyword selects tests with pytest only.", None
    quoted = " ".join(shlex.quote(t) for t in tests)
    if runner == "pytest":
        extra = ["-p", "no:cacheprovider", "-o", "junit_family=xunit1", f"--junitxml={junit}",
                 "-rfE", *(["-k", keyword] if keyword else [])]
        return f"{command} {shlex.join(extra)}" + (f" {quoted}" if quoted else ""), junit
    if runner in ("node", "npm-node"):
        opts = (f"--test-reporter=spec --test-reporter-destination=stdout "
                f"--test-reporter=junit --test-reporter-destination={junit}")
        tail = (f" -- {quoted}" if runner == "npm-node" else f" {quoted}") if quoted else ""
        return f"NODE_OPTIONS={shlex.quote(opts)} {command}{tail}", junit
    return command, None


# Returns: (file, line) of the deepest place in text inside workspace that a trace names
#   ("path:12:" pytest style, or "(/abs/path.js:12:3)" / "at path:12:3" node style), node_modules
#   and site-packages left out; ("", 0) when none.
def _where(text: str, workspace: Path) -> tuple[str, int]:
    found: list[tuple[str, int]] = []
    for m in re.finditer(r"(?:^|[\s(])((?:/|\.{0,2}/)?[\w./@+-]+\.\w+):(\d+)(?::\d+)?(?=[:)\s]|$)",
                         text, re.MULTILINE):
        raw, line = m.group(1), int(m.group(2))
        p = Path(raw)
        if p.is_absolute():
            try:
                raw = str(p.resolve().relative_to(workspace))
            except (ValueError, OSError):
                continue
        if "node_modules" in raw or "site-packages" in raw or raw.startswith(("node:", "<")):
            continue
        if (workspace / raw).is_file():
            found.append((raw, line))
    return found[-1] if found else ("", 0)


# Returns: The last TRACE_LINES non-empty lines of text, each at most 200 characters.
def _short(text: str) -> list[str]:
    lines = [ln.rstrip()[:200] for ln in (text or "").splitlines() if ln.strip()]
    return lines[-TRACE_LINES:]


# Returns: The test id of a JUnit case: file::Class::name for pytest (xunit1), file::name for
#   node, else classname::name.
def _case_id(el: ET.Element, workspace: Path) -> str:
    name, cls, file = el.get("name") or "", el.get("classname") or "", el.get("file") or ""
    if file:
        p = Path(file)
        if p.is_absolute():
            try:
                file = str(p.resolve().relative_to(workspace))
            except (ValueError, OSError):
                pass
        module = file.rsplit(".", 1)[0].replace("/", ".")
        rest = cls[len(module) + 1:] if cls.startswith(module + ".") else ""
        return "::".join(x for x in (file, rest.replace(".", "::"), name) if x)
    return f"{cls}::{name}" if cls else name


# Returns: The structured result of a JUnit report ({"counts", "failures"}), or None when the
#   report is missing or is not a JUnit document.
def parse_junit(path: Path, workspace: Path) -> dict | None:
    try:
        root = ET.fromstring(path.read_bytes())
    except (OSError, ET.ParseError):
        return None
    if root.tag not in ("testsuites", "testsuite"):
        return None
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    failures = []
    for el in root.iter("testcase"):
        bad = next(((tag, el.find(tag)) for tag in ("error", "failure")
                    if el.find(tag) is not None), None)
        if bad is None:
            counts["skipped" if el.find("skipped") is not None else "passed"] += 1
            continue
        tag, child = bad
        counts["errors" if tag == "error" else "failed"] += 1
        message = (child.get("message") or "").strip()
        file, line = _where(child.text or "", workspace)
        if not file and el.get("file"):
            file = _case_id(el, workspace).split("::")[0]
            line = int(el.get("line") or -1) + 1 if (el.get("line") or "").isdigit() else 0
        failures.append({"id": _case_id(el, workspace), "kind": "error" if tag == "error" else "failed",
                         "file": file, "line": line,
                         "message": message.splitlines()[0][:300] if message else "",
                         "trace": _short(child.text or message)})
    return {"counts": counts, "failures": failures}


_NODE_COUNT = re.compile(r"^(?:ℹ|#) (pass|fail|skipped|todo|cancelled) (\d+)\s*$", re.MULTILINE)
_JEST_COUNT = re.compile(r"^Tests:\s+(.*\d+ total)\s*$", re.MULTILINE)
_GO_CASE = re.compile(r"^\s*--- (PASS|FAIL|SKIP): (\S+)", re.MULTILINE)
_CARGO = re.compile(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored")


# Returns: The structured result read from a runner's output ({"counts", "failures"}): pytest's
#   closing summary and FAILED lines, node's spec or TAP summary and failing tests, jest's
#   Tests line, go test's case lines, cargo's test result lines; None when nothing is found.
def parse_output(output: str, runner: str, workspace: Path) -> dict | None:
    from harness.record.check_provenance import counts_from_output
    from harness.runtime.testing import failing_test_ids

    out = output or ""
    got = counts_from_output(out)
    if got:
        counts = {"passed": got.get("passed", 0), "failed": got.get("failed", 0),
                  "errors": got.get("errors", 0), "skipped": got.get("skipped", 0)}
        # Each failure's own section: "____ TestClass.test_name ____" to the next header.
        heads = list(re.finditer(r"^_{3,} (.+?) _{3,}$", out, re.MULTILINE))
        sections = {h.group(1): out[h.end():heads[i + 1].start() if i + 1 < len(heads)
                                    else len(out)] for i, h in enumerate(heads)}
        failures = []
        for tid in failing_test_ids(out)[:MAX_FAILURES]:
            section = sections.get(".".join(tid.split("::")[1:]), "")
            file, line = _where(section, workspace) if section else ("", 0)
            m = re.search(rf"^(?:FAILED|ERROR) {re.escape(tid)} - (.*)$", out, re.MULTILINE)
            failures.append({"id": tid, "kind": "failed", "file": file or tid.split("::")[0],
                             "line": line, "message": m.group(1)[:300] if m else "",
                             "trace": _short(section)})
        return {"counts": counts, "failures": failures}
    node = {k: int(v) for k, v in _NODE_COUNT.findall(out)}
    if node:
        failures = []
        for m in re.finditer(r"^test at (\S+?):(\d+):\d+\n✖ (.+?)(?: \([\d.]+m?s\))?$", out,
                             re.MULTILINE):
            failures.append({"id": f"{m.group(1)}::{m.group(3)}", "kind": "failed",
                             "file": m.group(1), "line": int(m.group(2)), "message": "",
                             "trace": []})
        return {"counts": {"passed": node.get("pass", 0), "failed": node.get("fail", 0),
                           "errors": node.get("cancelled", 0),
                           "skipped": node.get("skipped", 0) + node.get("todo", 0)},
                "failures": failures[:MAX_FAILURES]}
    m = _JEST_COUNT.search(out)
    if m:
        c = {w: int(n) for n, w in re.findall(r"(\d+) (failed|passed|skipped|todo)", m.group(1))}
        return {"counts": {"passed": c.get("passed", 0), "failed": c.get("failed", 0),
                           "errors": 0, "skipped": c.get("skipped", 0) + c.get("todo", 0)},
                "failures": []}
    cases = _GO_CASE.findall(out)
    if cases:
        failures = []
        for name in [n for s, n in cases if s == "FAIL"][:MAX_FAILURES]:
            at = re.search(rf"--- FAIL: {re.escape(name)} .*\n\s+(\S+?\.go):(\d+): (.*)", out)
            failures.append({"id": name, "kind": "failed", "file": at.group(1) if at else "",
                             "line": int(at.group(2)) if at else 0,
                             "message": at.group(3)[:300] if at else "", "trace": []})
        return {"counts": {"passed": sum(s == "PASS" for s, _ in cases),
                           "failed": sum(s == "FAIL" for s, _ in cases), "errors": 0,
                           "skipped": sum(s == "SKIP" for s, _ in cases)}, "failures": failures}
    cargo = _CARGO.findall(out)
    if cargo:
        return {"counts": {"passed": sum(int(p) for p, _, _ in cargo),
                           "failed": sum(int(f) for _, f, _ in cargo), "errors": 0,
                           "skipped": sum(int(i) for _, _, i in cargo)}, "failures": []}
    return None


# Runs the tests for place: the whole suite, or tests (ids or paths) and keyword (pytest -k).
# Returns: {"by": "agent", "command", "runner", "state": "passed"|"failed"|"no_tests"|"error"|
#   "timeout"|"stopped"|"refused", "exit_code", "seconds", "counts", "from": "junit"|"output"|"",
#   "failures": [{"id", "kind", "file", "line", "message", "trace"}], "output_tail", "error"}.
# Side effects: Runs the repository's code confined (harness.runtime.untrusted, kind TESTS):
#   writes only the workspace (when the agent may) and a scratch folder; the whole process
#   tree is stopped at the end, on timeout or when cancel is set.
def run_tests(place: Place, *, tests: Sequence[str] = (), keyword: str = "",
              timeout: int = TEST_TIMEOUT, cancel: threading.Event | None = None) -> dict:
    from harness.runtime import untrusted
    from harness.runtime.confine_check import ConfinementRefused

    res: dict = {"by": "agent", "command": "", "runner": "", "state": "refused",
                 "exit_code": None, "seconds": 0.0, "counts": {}, "from": "",
                 "failures": [], "output_tail": "", "error": ""}
    picked = []
    for t in list(tests or [])[:50]:
        t = str(t).strip()
        head, sep, rest = t.partition("::")
        rel = place.rel(head, "test path")
        if rel.startswith("!") or not t or len(t) > 300 or "\n" in t:
            res["error"] = rel[1:] if rel.startswith("!") else f"{t!r} is not a test id or path."
            return res
        picked.append((rel or ".") + sep + rest)
    command = test_command(place)
    if not command:
        res["error"] = ("Haskap found no test command for this repository, and the run names "
                        "none.")
        return res
    runner = runner_of(command, place.workspace)
    out = place.out_dir("tests")
    full, junit = build_command(command, runner, picked, keyword.strip(), out)
    res.update(command=command, runner=runner)
    if full.startswith("!"):
        res["error"] = full[1:]
        return res
    timeout = max(1, min(int(timeout or TEST_TIMEOUT), MAX_TEST_TIMEOUT))
    hidden, readable = place.scope
    started = time.monotonic()
    try:
        proc = untrusted.run(full, kind=untrusted.TESTS, cwd=place.workspace, writable=[out],
                             timeout=timeout, cwd_writable=place.writes_workspace(),
                             cancel=cancel, max_output=KEEP_OUTPUT,
                             scope=(hidden, [*readable, str(out)]) if hidden else None)
        output, code = proc.stdout + proc.stderr, proc.returncode
        state = ""
    except untrusted.Cancelled as exc:
        output, code, state = (exc.stdout or "") + (exc.stderr or ""), None, "stopped"
    except subprocess.TimeoutExpired as exc:
        said = [x if isinstance(x, str) else (x or b"").decode("utf-8", "replace")
                for x in (exc.stdout, exc.stderr)]
        output, code, state = "".join(said), None, "timeout"
    except (ConfinementRefused, OSError, ValueError) as exc:
        res.update(state="error", error=f"The tests could not be started confined: {exc}")
        return res
    res["seconds"] = round(time.monotonic() - started, 2)
    res["exit_code"] = code
    parsed = parse_junit(junit, place.workspace) if junit is not None and not state else None
    res["from"] = "junit" if parsed else ""
    if parsed is None:
        parsed = parse_output(output, runner, place.workspace)
        res["from"] = "output" if parsed else ""
    if parsed:
        res["counts"], res["failures"] = parsed["counts"], parsed["failures"][:MAX_FAILURES]
    lines = output.rstrip().splitlines()
    res["output_tail"] = "\n".join(ln[:300] for ln in lines[-TAIL_LINES:])
    if state:
        res["state"] = state
    elif code == 126:
        res.update(state="error", error="The confinement refused to start the tests.")
    elif (parsed and sum(parsed["counts"].values()) == 0) or (code == 5 and runner == "pytest"):
        res["state"] = "no_tests"
    elif code == 0:
        res["state"] = "passed"
    else:
        res["state"] = "failed"
    return res


# Returns: The text the agent reads for a run_tests result.
def tests_text(res: dict) -> str:
    if res["state"] == "refused" or (res["state"] == "error" and not res["command"]):
        return res["error"]
    c = res["counts"]
    head = {"passed": "Passed", "failed": "Failed", "no_tests": "No tests ran",
            "error": "Not run", "timeout": "Stopped at the time limit",
            "stopped": "Stopped (interrupted)"}[res["state"]]
    lines = [f"Your own test run ({head}): {res['command']}"
             + (f", exit code {res['exit_code']}" if res["exit_code"] is not None else "")
             + f", {res['seconds']} s.",
             ("This is your run, not Haskap's check: Haskap runs the tests itself on the "
              "candidate you submit.")]
    if res["error"]:
        lines.append(res["error"])
    if c:
        lines.append(f"{c.get('passed', 0)} passed, {c.get('failed', 0)} failed, "
                     f"{c.get('errors', 0)} errors, {c.get('skipped', 0)} skipped "
                     f"(read from the {'JUnit report' if res['from'] == 'junit' else 'output'}).")
    for f in res["failures"]:
        where = f"{f['file']}:{f['line']}" if f["file"] and f["line"] else (f["file"] or "?")
        lines.append(f"- {f['kind'].upper()} {f['id']} at {where}"
                     + (f": {f['message']}" if f["message"] else ""))
        lines += [f"    {t}" for t in f["trace"]]
    if not c or not res["failures"] and res["state"] != "passed":
        lines += ["Output (last lines):", res["output_tail"] or "(none)"]
    return "\n".join(lines)


# ------------------------------------------------------------------ code_search

# Searches place's workspace for query (a Python regular expression, or literal text).
# Inputs: path is a file or folder in the workspace ("" for all of it); glob filters file names
#   or relative paths (fnmatch); context lines before and after each match (0..5).
# Returns: {"matches": [{"file", "line", "text", "before", "after"}], "files_read",
#   "files_matched", "truncated", "skipped"} or {"error": sentence}.
# Side effects: Runs code_search_worker confined (harness.runtime.untrusted, kind PROBES: no
#   network, writes nothing, the agent's read scope), stopped after SEARCH_TIMEOUT seconds or
#   when cancel is set.
def search_code(place: Place, query: str, *, literal: bool = False, ignore_case: bool = False,
                path: str = "", glob: str = "", context: int = 0, max_results: int = 50,
                cancel: threading.Event | None = None) -> dict:
    from harness.decide.gate import _glob_to_regex
    from harness.runtime import untrusted
    from harness.runtime.confine_check import ConfinementRefused

    if not query:
        return {"error": "Give the text or regular expression to look for."}
    rel = place.rel(path)
    if rel.startswith("!"):
        return {"error": rel[1:]}
    if rel and not (place.workspace / rel).exists():
        return {"error": f"There is no {rel} in your copy."}
    req = {"root": str(place.workspace), "query": query[:1000], "literal": bool(literal),
           "ignore_case": bool(ignore_case), "path": rel, "glob": (glob or "")[:200],
           "context": max(0, min(int(context or 0), 5)),
           "max_results": max(1, min(int(max_results or 50), MAX_RESULTS)),
           "secret": [_glob_to_regex(p).pattern for p in place.secret]}
    d = place.out_dir("search")
    (d / "request.json").write_text(json.dumps(req))
    hidden, readable = place.scope
    try:
        proc = untrusted.run([sys.executable, "-I", "-S", str(WORKER), str(d / "request.json")],
                             kind=untrusted.PROBES, cwd=place.workspace, cwd_writable=False,
                             timeout=SEARCH_TIMEOUT, cancel=cancel, max_output=4_000_000,
                             scope=(hidden, [*readable, str(d), str(WORKER)]) if hidden else None)
    except untrusted.Cancelled:
        return {"error": "The search was stopped."}
    except subprocess.TimeoutExpired:
        return {"error": f"The search did not end within {SEARCH_TIMEOUT} s; narrow it with "
                         "path or glob, or a simpler expression."}
    except (ConfinementRefused, OSError, ValueError) as exc:
        return {"error": f"The search could not be started confined: {exc}"}
    try:
        got = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": "The search ended without an answer: "
                         + (proc.stderr.strip().splitlines() or ["no output"])[-1][:300]}
    return got


# Returns: The text the agent reads for a code_search answer: matches as file:line:text,
#   context lines as file-line-text, groups apart with "--", at most MAX_TEXT characters.
def search_text(got: dict, query: str) -> str:
    if got.get("error"):
        return got["error"]
    ms = got.get("matches") or []
    sk = {k: v for k, v in (got.get("skipped") or {}).items() if v}
    head = (f"{len(ms)} match{'es' if len(ms) != 1 else ''} in {got.get('files_matched', 0)} "
            f"file(s) for {query!r} ({got.get('files_read', 0)} files read"
            + ("; skipped: " + ", ".join(f"{v} {k}" for k, v in sk.items()) if sk else "")
            + ")" + ("; more not shown, narrow the search" if got.get("truncated") else "")
            + ":")
    lines = [head]
    for m in ms:
        if m["before"] or m["after"]:
            lines.append("--")
        first = m["line"] - len(m["before"])
        lines += [f"{m['file']}-{first + i}-{t}" for i, t in enumerate(m["before"])]
        lines.append(f"{m['file']}:{m['line']}:{m['text']}")
        lines += [f"{m['file']}-{m['line'] + 1 + i}-{t}" for i, t in enumerate(m["after"])]
    text = "\n".join(lines)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n(cut: narrow the search)"


# ------------------------------------------------------------------ git_history

# Runs one read-only git command in place's workspace: confined with nothing writable, the
#   agent's read scope, no optional locks.
# Returns: (exit code, stdout, stderr); (1, "", why) when git could not be started confined.
def _git(place: Place, *args: str) -> tuple[int, str, str]:
    from harness.runtime import host_git
    from harness.runtime.confine_check import ConfinementRefused

    hidden, readable = place.scope
    try:
        p = host_git.run_confined(place.workspace, "--no-optional-locks", *args, writable=(),
                                  timeout=GIT_TIMEOUT, hidden=hidden, readable=readable)
    except subprocess.TimeoutExpired:
        return 1, "", f"git did not end within {GIT_TIMEOUT} s"
    except (ConfinementRefused, OSError, ValueError) as exc:
        return 1, "", f"git could not be started confined: {exc}"
    return p.returncode, p.stdout, p.stderr


# Returns: The full commit id of rev when it is a commit in HEAD's history, else a refusal
#   sentence starting with "!".
def _commit(place: Place, rev: str) -> str:
    rev = (rev or "HEAD").strip()
    if not _REV.match(rev):
        return f"!{rev!r} is not a commit id (hex) or HEAD, HEAD~n, HEAD^."
    code, sha, _ = _git(place, "rev-parse", "--verify", "--quiet", "--end-of-options",
                        rev + "^{commit}")
    sha = sha.strip()
    if code != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        return f"!There is no commit {rev} in your copy."
    code, _, _ = _git(place, "merge-base", "--is-ancestor", sha, "HEAD")
    if code != 0:
        return f"!{rev} is not in your copy's history (HEAD and its ancestors)."
    return sha


# Returns: text cut to MAX_TEXT characters, saying so.
def _cut(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n(cut at the output limit)"


# Answers one git_history request.
# Inputs: op "log" (HEAD's history, newest first; of path when given; files lists each
#   commit's changed files), "blame" (of path at commit, lines start..end) or "show" (a commit:
#   its message and diff, of path only when given).
# Returns: (text, is_error).
def git_history(place: Place, op: str, *, path: str = "", commit: str = "",
                max_count: int = 20, start_line: int = 1, end_line: int = 0,
                files: bool = False) -> tuple[str, bool]:
    from harness.runtime.host_git import DIFF_FLAGS

    if not (place.workspace / ".git").exists():
        return ("Your copy has no git history (a review copy holds the files only).", True)
    rel = place.rel(path)
    if rel.startswith("!"):
        return rel[1:], True
    if op == "log":
        n = max(1, min(int(max_count or 20), MAX_LOG))
        code, out, err = _git(place, "log", "--no-color", f"--max-count={n}", "--date=iso-strict",
                              "--format=%H%x1f%ad%x1f%an%x1f%s", *(["--name-status"] if files else []),
                              "HEAD", "--", *([rel] if rel else []))
        if code != 0:
            return f"git log failed: {err.strip()[:300]}", True
        lines = []
        for ln in out.splitlines():
            parts = ln.split("\x1f")
            if len(parts) == 4:
                lines.append(f"{parts[0][:12]} {parts[1]} {parts[2]}: {parts[3]}")
            elif ln.strip() and not place.secret_path(ln.split("\t")[-1]):
                lines.append("    " + ln)
        return _cut("\n".join(lines) or "No commits" + (f" touch {rel}." if rel else ".")), False
    sha = _commit(place, commit)
    if sha.startswith("!"):
        return sha[1:], True
    if op == "blame":
        if not rel:
            return "Name the file to blame (path).", True
        start = max(1, int(start_line or 1))
        end = int(end_line or 0) or start + 199
        end = min(max(end, start), start + 499)
        code, out, err = _git(place, "blame", "--line-porcelain", f"-L{start},{end}", sha,
                              "--", rel)
        if code != 0:
            return f"git blame failed: {err.strip()[:300]}", True
        lines, meta = [], {}
        for ln in out.splitlines():
            if ln.startswith("\t"):
                lines.append(f"{meta.get('sha', '')[:12]} {meta.get('author', '')[:24]:<24} "
                             f"{meta.get('date', '')} {meta.get('line', '')}: {ln[1:][:300]}")
                continue
            head, _, rest = ln.partition(" ")
            if re.fullmatch(r"[0-9a-f]{40,64}", head):
                meta = {"sha": head, "line": rest.split(" ")[1] if " " in rest else ""}
            elif head == "author":
                meta["author"] = rest
            elif head == "author-time" and rest.isdigit():
                meta["date"] = time.strftime("%Y-%m-%d", time.gmtime(int(rest)))
        return _cut(f"{rel} at {sha[:12]}, lines {start}-{end}:\n" + "\n".join(lines)), False
    # show
    code, names, err = _git(place, "show", "--no-color", "--format=", "--name-only",
                            "--no-renames", sha)
    if code != 0:
        return f"git show failed: {err.strip()[:300]}", True
    changed = [n for n in names.splitlines() if n.strip()]
    if rel:
        changed = [n for n in changed if n == rel or n.startswith(rel + "/")]
    shown = [n for n in changed if not place.secret_path(n)]
    hidden_n = len(changed) - len(shown)
    code, head_text, err = _git(place, "show", "--no-color", "--no-patch", "--date=iso-strict",
                                "--format=commit %H%nAuthor: %an%nDate: %ad%n%n%B", sha)
    if code != 0:
        return f"git show failed: {err.strip()[:300]}", True
    diff = ""
    if shown:
        code, diff, err = _git(place, "show", *DIFF_FLAGS, "--format=", "--stat", "--patch",
                               sha, "--", *shown[:200])
        if code != 0:
            return f"git show failed: {err.strip()[:300]}", True
    note = (f"\n({hidden_n} file(s) not shown: they may hold credentials.)" if hidden_n else "")
    return _cut(head_text.rstrip() + "\n\n" + (diff or "(no changes"
                                                + (f" to {rel}" if rel else "") + ")") + note), False


# ------------------------------------------------------------------ SDK tools

# The executor the three tools share: the place, a per-tool call limit, and a cancel event
# set on an interrupt or close (a running test or search is stopped).
class _DevExecutor(ToolExecutor):
    tool = ""

    # Inputs: place is the agent's Place.
    def __init__(self, place: Place):
        self.place, self.calls = place, 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # Stops a running test or search process tree (the SDK calls it on an interrupt).
    def interrupt(self) -> None:
        self._cancel.set()

    # Stops a running test or search process tree when the agent is closed.
    def close(self) -> None:
        self._cancel.set()

    # Returns: A fresh cancel event for one call, or None when the call limit is reached.
    def begin(self) -> threading.Event | None:
        with self._lock:
            if self.calls >= MAX_CALLS[self.tool]:
                return None
            self.calls += 1
            self._cancel = threading.Event()
            return self._cancel


_LIMIT = "The limit of {n} calls of this tool for this task is reached."


# Runs the repository's tests, or some of them.
class HaskapTestRunAction(Action):
    tests: list[str] = Field(default_factory=list, max_length=50, description=(
        "Tests to run, in your copy (relative to it, or absolute inside it): files, folders "
        "or test ids (pytest: "
        "tests/test_x.py::test_name; node: test files). Empty: the whole suite."))
    keyword: str = Field(default="", max_length=200, description=(
        "pytest only: run the tests whose names match this -k expression."))
    timeout_seconds: int = Field(default=TEST_TIMEOUT, ge=10, le=MAX_TEST_TIMEOUT, description=(
        "Stop the run after this many seconds."))


# The tool's answer: text, with the structured result.
class HaskapTestRunObservation(Observation):
    result: dict = Field(default_factory=dict)


# Runs tests confined and reports counts and each failure's place.
class TestRunExecutor(_DevExecutor):
    tool = TEST_TOOL

    # Returns: The run's result as text (counts, failures with file:line, message and short
    #   trace), or why it did not run.
    def __call__(self, action: HaskapTestRunAction, conversation=None) -> HaskapTestRunObservation:
        cancel = self.begin()
        if cancel is None:
            return HaskapTestRunObservation.from_text(
                text=_LIMIT.format(n=MAX_CALLS[self.tool]), is_error=True)
        res = run_tests(self.place, tests=action.tests, keyword=action.keyword,
                        timeout=action.timeout_seconds, cancel=cancel)
        return HaskapTestRunObservation.from_text(
            text=tests_text(res), is_error=res["state"] in ("refused", "error"), result=res)


_TEST_DESCRIPTION = f"""Run the repository's tests (or some of them) and get structured results.

Runs the repository's test command (the one Haskap's checks use) in your copy, confined: no
network but package registries, writes only your copy and a scratch folder, at most
{MAX_TEST_TIMEOUT} s. You get passed / failed / errors / skipped counts and, for each failure,
its test id, the file:line where it failed, the message and a short trace. Give tests to run
only those (files or ids), and keyword for pytest -k. This is your own run: Haskap runs the
tests itself on the candidate you submit."""


# Registers run_tests with the SDK.
class HaskapTestRunTool(ToolDefinition[HaskapTestRunAction, HaskapTestRunObservation]):
    name = TEST_NAME

    # Returns: The tool bound to one agent's copy, writable places, scratch and test command.
    @classmethod
    def create(cls, conv_state, writable: list[str] | None = None,  # type: ignore[override]
               scratch: str = "", command: str = "",
               secret: list[str] | None = None) -> Sequence[ToolDefinition]:
        place = Place(conv_state.workspace.working_dir, writable=writable or [],
                      scratch=scratch, command=command, secret=secret)
        return [cls(description=_TEST_DESCRIPTION, action_type=HaskapTestRunAction,
                    observation_type=HaskapTestRunObservation,
                    annotations=ToolAnnotations(title=TEST_NAME, readOnlyHint=False,
                                                destructiveHint=False, idempotentHint=False,
                                                openWorldHint=False),
                    executor=TestRunExecutor(place))]


# Searches the code in the agent's copy.
class HaskapCodeSearchAction(Action):
    query: str = Field(max_length=1000, description=(
        "What to look for: a Python regular expression, or plain text with literal true."))
    literal: bool = Field(default=False, description="Match query as plain text.")
    ignore_case: bool = Field(default=False, description="Ignore upper and lower case.")
    path: str = Field(default="", description=(
        "A file or folder in your copy to search, relative to it or absolute inside it "
        "(default: all of it)."))
    glob: str = Field(default="", max_length=200, description=(
        "Only files whose name or relative path matches this pattern, like *.py or src/*.ts."))
    context: int = Field(default=0, ge=0, le=5, description="Lines shown before and after each match.")
    max_results: int = Field(default=50, ge=1, le=MAX_RESULTS, description="At most this many matches.")


# The tool's answer: text, with the structured matches.
class HaskapCodeSearchObservation(Observation):
    result: dict = Field(default_factory=dict)


# Runs code searches confined.
class CodeSearchExecutor(_DevExecutor):
    tool = SEARCH_TOOL

    # Returns: The matches as file:line:text lines, or why there are none.
    def __call__(self, action: HaskapCodeSearchAction,
                 conversation=None) -> HaskapCodeSearchObservation:
        cancel = self.begin()
        if cancel is None:
            return HaskapCodeSearchObservation.from_text(
                text=_LIMIT.format(n=MAX_CALLS[self.tool]), is_error=True)
        got = search_code(self.place, action.query, literal=action.literal,
                          ignore_case=action.ignore_case, path=action.path, glob=action.glob,
                          context=action.context, max_results=action.max_results, cancel=cancel)
        return HaskapCodeSearchObservation.from_text(text=search_text(got, action.query),
                                                     is_error=bool(got.get("error")), result=got)


_SEARCH_DESCRIPTION = f"""Search the code in your copy: a regular expression or plain text.

Answers file:line:text for each match (with context lines when asked), at most
{MAX_RESULTS} matches. Skips .git, node_modules, virtual environments and caches, binary
files, files over 1 MB, symbolic links and files that may hold credentials. Changes nothing."""


# Registers code_search with the SDK.
class HaskapCodeSearchTool(ToolDefinition[HaskapCodeSearchAction, HaskapCodeSearchObservation]):
    name = SEARCH_NAME

    # Returns: The tool bound to one agent's copy and scratch folder.
    @classmethod
    def create(cls, conv_state, writable: list[str] | None = None,  # type: ignore[override]
               scratch: str = "", secret: list[str] | None = None,
               **_params) -> Sequence[ToolDefinition]:
        place = Place(conv_state.workspace.working_dir, writable=writable or [],
                      scratch=scratch, secret=secret)
        return [cls(description=_SEARCH_DESCRIPTION, action_type=HaskapCodeSearchAction,
                    observation_type=HaskapCodeSearchObservation,
                    annotations=ToolAnnotations(title=SEARCH_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=CodeSearchExecutor(place))]


# Reads the git history of the agent's copy.
class HaskapGitHistoryAction(Action):
    op: Literal["log", "blame", "show"] = Field(description=(
        "log: commits of HEAD's history, newest first (of path when given). blame: who last "
        "changed each line of path (start_line..end_line) at commit. show: one commit's "
        "message and diff (of path only, when given)."))
    path: str = Field(default="", description=(
        "A file or folder in your copy, relative to it or absolute inside it."))
    commit: str = Field(default="", max_length=64, description=(
        "For blame and show: a commit id, HEAD, HEAD~n or HEAD^ (default HEAD). Only commits "
        "in your copy's history."))
    max_count: int = Field(default=20, ge=1, le=MAX_LOG, description="For log: at most this many commits.")
    files: bool = Field(default=False, description="For log: list each commit's changed files.")
    start_line: int = Field(default=1, ge=1, description="For blame: the first line.")
    end_line: int = Field(default=0, ge=0, description="For blame: the last line (default: 200 lines).")


# The tool's answer (text).
class HaskapGitHistoryObservation(Observation):
    pass


# Answers git history requests, read only.
class GitHistoryExecutor(_DevExecutor):
    tool = GIT_TOOL

    # Returns: The log, blame or commit, or why not.
    def __call__(self, action: HaskapGitHistoryAction,
                 conversation=None) -> HaskapGitHistoryObservation:
        if self.begin() is None:
            return HaskapGitHistoryObservation.from_text(
                text=_LIMIT.format(n=MAX_CALLS[self.tool]), is_error=True)
        text, error = git_history(self.place, action.op, path=action.path, commit=action.commit,
                                  max_count=action.max_count, start_line=action.start_line,
                                  end_line=action.end_line, files=action.files)
        return HaskapGitHistoryObservation.from_text(text=text, is_error=error)


_GIT_DESCRIPTION = """Read your copy's git history: log, blame, and past commits with their diffs.

Read only: it runs only git log, git blame and git show, with nothing writable, on commits in
your copy's history (HEAD and its ancestors). Files that may hold credentials are not shown."""


# Registers git_history with the SDK.
class HaskapGitHistoryTool(ToolDefinition[HaskapGitHistoryAction, HaskapGitHistoryObservation]):
    name = GIT_NAME

    # Returns: The tool bound to one agent's copy.
    @classmethod
    def create(cls, conv_state, writable: list[str] | None = None,  # type: ignore[override]
               scratch: str = "", secret: list[str] | None = None,
               **_params) -> Sequence[ToolDefinition]:
        place = Place(conv_state.workspace.working_dir, writable=writable or [],
                      scratch=scratch, secret=secret)
        return [cls(description=_GIT_DESCRIPTION, action_type=HaskapGitHistoryAction,
                    observation_type=HaskapGitHistoryObservation,
                    annotations=ToolAnnotations(title=GIT_NAME, readOnlyHint=True,
                                                destructiveHint=False, idempotentHint=True,
                                                openWorldHint=False),
                    executor=GitHistoryExecutor(place))]


for _name, _cls in ((TEST_TOOL, HaskapTestRunTool), (SEARCH_TOOL, HaskapCodeSearchTool),
                    (GIT_TOOL, HaskapGitHistoryTool)):
    register_tool(_name, _cls)


# Returns: The SDK tool specs of the developer tools names (REGISTRY names) for one agent: its
#   writable places, scratch folder, the run's test command and the gate's secret paths.
def tool_specs(names, *, writable: Sequence[Path | str], scratch: Path | str,
               command: str = "", secret: Sequence[str] | None = None) -> list:
    from harness.agents.roles import sdk

    params: dict = {"writable": [str(p) for p in writable], "scratch": str(scratch)}
    if secret is not None:
        params["secret"] = list(secret)
    # Through roles.sdk, the factory that checks each SDK model's fields as it is built.
    return [sdk(Tool, name=n, params={**params, **({"command": command} if n == TEST_TOOL
                                                   else {})})
            for n in REGISTRY if n in names]
