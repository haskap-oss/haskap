# harness/decide/criterion_checks.py
# Purpose: Objective checks of acceptance criteria whose words state a checkable fact, read from the candidate's tree, diff and recorded test results.
# Used by: harness.decide.completeness (evaluate_run), harness.ui.evidence_view, harness.ui.server
#   (the targeted check), harness.ui.completeness_view (check_available), harness.github.publish
#   (overlay), harness.cli (`harness criterion-check`: CHECK_ID).
# A criterion is checked only when its whole text matches one of a few fixed sentence
# forms (claims_of); any other wording gives no check, and the criterion keeps the state
# its tests, records and reviews give it. The forms: a file exists; a Python file defines
# a function or class (with a parameter list, compared by count and names); a named test
# file holds pytest tests (how many, which function they call, which literal examples they
# assert); literal examples (`f('a') returns 'b'`) asserted by a test; a named command
# exits 0; dependency manifests unchanged; a path unmodified; and "if <path> exists, ..."
# (not applicable when the path is absent). Each check reads only what Haskap holds: the
# candidate's committed tree (files and their syntax trees, never imported or run), the
# diff's file list, the JUnit results of Haskap's own pytest runs and the recorded command
# results. A check passes only when every part is shown; it fails only when what it read
# refutes the criterion (a missing file, a name not defined, too few tests, a changed
# path, a failed command); anything else is inconclusive and changes nothing. A JUnit
# report is trusted as far as the process that wrote it (harness.decide.junit).
# The targeted check (run_targeted) does the same on the gated candidate after the run,
# on request: it exports the candidate's commit from a clean copy of its branch, has the
# caller's runner run the named test file with pytest (the UI's runner starts a
# `harness criterion-check` child inside the run sandbox, harness.runtime.sandbox, which
# runs it through completeness.run_marked_tests: harness.runtime.untrusted, kind TESTS.
# There the tests read only what that sandbox shows (the checkout, the target repository
# and the staged copy; no home directory, none of Haskap's data, config or credentials,
# no other run's record, no provider key), write only their own copy of the tree, their
# report folder and their scratch directory, and reach only package registries through
# the allow-listing proxy; the candidate's code never runs in the UI process), reads the
# files' syntax trees itself from its own export, and appends the result to
# <run>/criterion_checks.jsonl. A behaviour criterion no form fits, that only a reviewer's
# account or nothing supports, is verified the same way by running the tests of the change
# that name it (covers:) or share its terms (linked_tests). It never changes the candidate or
# adds a test, asks no model, and records nothing while a publication of the run runs or an
# approval is open. overlay applies the latest recorded result per criterion to a completeness
# record of the same candidate; that is what the run page and approval read.

from __future__ import annotations

import ast
import contextlib
import fcntl
import json
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

RECORD = "criterion_checks.jsonl"
# The name of a targeted check's staged directory in the runs folder (the UI's runner and
# `harness criterion-check`).
CHECK_ID = re.compile(r"criterion-check-[0-9a-f]{12}")
# At most this many targeted checks are recorded for one run.
MAX_TARGETED = 40
# What a targeted check records and shows as its source.
BY = "haskap:check"
NAME = "Haskap's objective check"
# The claim a targeted check of a criterion's linked tests records (run_targeted_many).
LINKED = "linked_tests"

MANIFESTS = frozenset({
    "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt", "requirements-dev.txt",
    "pipfile", "pipfile.lock", "poetry.lock", "uv.lock", "package.json", "package-lock.json",
    "yarn.lock", "pnpm-lock.yaml", "cargo.toml", "cargo.lock", "go.mod", "go.sum", "gemfile",
    "gemfile.lock", "environment.yml"})
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
            "eight": 8, "nine": 9, "ten": 10, "both": 2}

# ---------------------------------------------------------------- the sentence forms

_TICK = "[`'\"]?"
_EXT = (r"(?:py|js|ts|tsx|jsx|go|rs|java|rb|md|json|yaml|yml|toml|txt|html|css|sh|cfg|ini|"
        r"csv|sql|c|h|lock)")
_P = rf"{_TICK}(?P<{{name}}>[\w.-]+(?:/[\w.-]+)*\.{_EXT}|[\w.-]+(?:/[\w.-]+)*/){_TICK}"
_IDENT = r"[A-Za-z_]\w*"
_ROOT = r"(?:\s+(?:exists\s+)?(?:at|in)\s+the\s+(?:repository|repo|project)(?:'s)?\s+root)"
_END = r"\s*\.?\s*$"


# Returns: "<n> <word>", with "s" added to word unless n is 1.
def _counted(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# Returns: The path pattern with its group named `name`.
def _path(name: str = "path") -> str:
    return _P.replace("{name}", name)


_FILE_EXISTS = re.compile(
    r"^(?:an?\s+|the\s+)?(?:new\s+)?(?:file\s+|module\s+|folder\s+|directory\s+)?" + _path()
    + r"\s+(?:exists|is\s+present|is\s+(?:created|added))(?P<root>" + _ROOT + r")?" + _END,
    re.IGNORECASE)
_DEFINES = re.compile(
    r"^(?:an?\s+|the\s+)?(?:python\s+)?(?:module\s+|file\s+)?" + _path() + r"(?P<root>" + _ROOT
    + r")?\s+(?:defines|contains|provides|exposes|has)\s+(?:an?\s+|the\s+|one\s+)?(?:public\s+)?"
    r"(?P<what>function|class|method)?\s*(?:named\s+|called\s+)?`?(?P<name>" + _IDENT
    + r")(?P<sig>\([^()]*\))?`?(?:\s+(?:function|class))?" + _END, re.IGNORECASE)
_DEFINED_IN = re.compile(
    r"^(?:an?\s+|the\s+)?(?:function\s+|class\s+)?`?(?P<name>" + _IDENT
    + r")(?P<sig>\([^()]*\))?`?\s+is\s+defined\s+in\s+" + _path() + _END, re.IGNORECASE)
_QTY = (r"(?P<qty>a\s+few|several|some|multiple|one\s+or\s+more|at\s+least\s+(?:\d+|"
        + "|".join(_NUMBERS) + r")|\d+|" + "|".join(_NUMBERS) + r"|an?)")
_TEST_FILE = re.compile(
    r"^(?:an?\s+|the\s+)?(?:pytest\s+|test\s+)?(?:file\s+)?" + _path()
    + r"\s+(?:contains|has|includes|defines|holds)\s+" + _QTY
    + r"\s+(?P<passing>passing\s+)?(?:pytest\s+|unit\s+)?(?:test\s+)?"
    r"(?P<noun>cases?|tests?|test\s+functions?)"
    r"(?:\s+for\s+(?:the\s+)?(?:function\s+)?`?(?P<name>" + _IDENT + r")(?:\(\))?`?(?:\s+function)?)?"
    r"(?:\s*,?\s+(?:including|covering|with)\s+(?P<ex>.+?))?" + _END, re.IGNORECASE)
_THOSE = re.compile(r"^(?:those|these|the|both|the\s+above)\s*(?P<n>\d+|"
                    + "|".join(_NUMBERS) + r")?\s+examples?(?:\s+(?:above|from\s+AC\s*(?P<ac>\d+)|"
                    r"of\s+AC\s*(?P<of>\d+)))?$", re.IGNORECASE)
_COMMAND = re.compile(
    r"^(?:running\s+)?`?(?P<cmd>(?:python3?\s+-m\s+)?pytest(?:\s+[\w./=-]+)*)`?\s+"
    r"(?:passes|succeeds|exits\s+(?:with\s+)?(?:code\s+|status\s+)?0|runs\s+(?:green|"
    r"successfully|cleanly))(?:\s+on\s+the\s+change)?" + _END, re.IGNORECASE)
_MANIFESTS = re.compile(
    r"^(?:no\s+dependency\s+manifest\s+(?:is\s+|was\s+)?(?:changed|modified|edited)|"
    r"(?:the\s+)?dependency\s+manifests?\s+(?:is|are|stays?|remains?)\s+unchanged)" + _END,
    re.IGNORECASE)
_UNMODIFIED = re.compile(
    r"^(?:the\s+)?(?:file\s+|folder\s+)?" + _path() + r"\s+(?:is|stays|remains|is\s+left)\s+"
    r"(?:unchanged|unmodified|untouched|not\s+modified|not\s+changed)" + _END, re.IGNORECASE)
_NOT_MODIFY = re.compile(
    r"^(?:the\s+change\s+)?(?:does|do|must|should|will)\s+not\s+(?:modify|change|touch|edit)\s+"
    r"(?:the\s+)?(?:file\s+|folder\s+)?" + _path() + _END, re.IGNORECASE)
_CONDITION = re.compile(
    r"^(?:if|when)\s+" + _path() + r"\s+(?:exists|is\s+present)(?:\s+in\s+the\s+repository)?"
    r"\s*,\s*(?:then\s+)?(?P<rest>.+)$", re.IGNORECASE)
_STRING = r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\""
_LITERAL = re.compile(r"\s*(?:" + _STRING + r"|-?\d+(?:\.\d+)?|True|False|None)")
_VERB = re.compile(r"\s+(?:returns|==|gives|yields|evaluates\s+to|is)\s+", re.IGNORECASE)
_SEP = re.compile(r"\s*(?:,\s*(?:and\s+)?|;\s*|\s+and\s+)", re.IGNORECASE)


# Returns: The number a quantity word says at least: "a few", "some" and "multiple" 2,
#   "several" 3, "at least two" 2, "a" and "one or more" 1.
def _least(qty: str) -> int:
    q = " ".join(qty.lower().split())
    q = q.removeprefix("at least ")
    if q.isdigit():
        return int(q)
    if q in _NUMBERS:
        return _NUMBERS[q]
    if q in ("a", "an", "one or more"):
        return 1
    return 3 if q == "several" else 2


# Parses one example "name(args) returns value" at text[i:].
# Returns: ({"call", "name", "args", "want", "said"}, end) or None when it is not one.
def _example_at(text: str, i: int) -> tuple[dict, int] | None:
    m = re.compile(r"\s*`?(?P<name>" + _IDENT + r"(?:\." + _IDENT + r")*)\(").match(text, i)
    if not m:
        return None
    j, depth, quote = m.end(), 1, ""
    while j < len(text) and depth:
        ch = text[j]
        if quote:
            if ch == "\\":
                j += 1
            elif ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        j += 1
    if depth:
        return None
    call = text[m.start("name"):j]
    k = j + 1 if text[j:j + 1] == "`" else j
    verb = _VERB.match(text, k)
    if not verb:
        return None
    lit = _LITERAL.match(text, verb.end())
    if not lit:
        return None
    try:
        node = ast.parse(call, mode="eval").body
        want = ast.literal_eval(lit.group(0).strip())
        if not isinstance(node, ast.Call) or node.keywords:
            return None
        args = tuple(ast.literal_eval(a) for a in node.args)
    except (SyntaxError, ValueError):
        return None
    end = lit.end()
    if text[end:end + 1] == "`":
        end += 1
    name = m.group("name").rsplit(".", 1)[-1]
    return {"call": call, "name": name, "args": list(args), "want": want,
            "said": text[m.start("name"):end].strip()}, end


# Returns: The examples when the whole text is one or more examples ("f('a') returns 'b' and
#   f('') returns ''"), else None.
def examples_in(text: str) -> list[dict] | None:
    text = (text or "").strip().rstrip(".").strip()
    out, i = [], 0
    while True:
        got = _example_at(text, i)
        if got is None:
            return None
        out.append(got[0])
        i = got[1]
        if i >= len(text):
            return out
        sep = _SEP.match(text, i)
        if not sep or sep.end() >= len(text):
            return None
        i = sep.end()


# Returns: The examples "those two examples" refers to: of the criterion it names ("from
#   AC3"), else of the nearest earlier criterion whose whole text is examples, of the count
#   said; None when none fits.
def _referred(m: re.Match, others: Sequence[tuple[str, str]], own: str) -> list[dict] | None:
    n = m.group("n")
    want = (_NUMBERS.get(n.lower()) if n and not n.isdigit() else int(n) if n else None)
    named = m.group("ac") or m.group("of")
    ids = [cid for cid, _t in others]
    at = ids.index(own) if own in ids else len(ids)
    pool = ([t for cid, t in others if cid == f"AC{int(named)}"] if named
            else [t for _cid, t in reversed(others[:at])])
    for text in pool:
        found = examples_in(text)
        if found and (want is None or len(found) == want):
            return found
        if named:
            return None
    return None


# Reads a criterion's text as checkable claims.
# Inputs: others are every criterion of the task as (id, text), in order, so "those two
#   examples" can be resolved; own is this criterion's id.
# Returns: The claims, each {"check", ...}, when the whole text is one of the forms; []
#   otherwise (no check: the criterion keeps the state its other evidence gives).
def claims_of(text: str, others: Sequence[tuple[str, str]] = (), own: str = "") -> list[dict]:
    # Not collapsed: a quoted example keeps its spaces.
    t = str(text or "").strip()
    if not t:
        return []
    m = _CONDITION.match(t)
    if m:
        rest = claims_of(m.group("rest"), others, own)
        return [{"check": "condition", "path": m.group("path"), "then": rest}] if rest else []
    m = _FILE_EXISTS.match(t)
    if m:
        if m.group("root") and "/" in m.group("path").rstrip("/"):
            return []
        return [{"check": "file_exists", "path": m.group("path")}]
    m = _DEFINES.match(t) or _DEFINED_IN.match(t)
    if m and m.group("path").endswith(".py"):
        if m.groupdict().get("root") and "/" in m.group("path"):
            return []
        sig = m.group("sig")
        params = None
        if sig is not None:
            inner = sig[1:-1].strip()
            params = [p.strip() for p in inner.split(",")] if inner else []
            if any(not re.fullmatch(_IDENT, p) for p in params):
                return []
        what = (m.groupdict().get("what") or "").lower()
        return [{"check": "file_exists", "path": m.group("path")},
                {"check": "defines", "path": m.group("path"), "name": m.group("name"),
                 "params": params, "what": what}]
    m = _TEST_FILE.match(t)
    if m:
        from harness.decide.completeness import is_test_file

        path = m.group("path")
        if not is_test_file(path):
            return []
        examples: list[dict] = []
        if m.group("ex"):
            ex = m.group("ex").strip()
            those = _THOSE.match(ex)
            found = _referred(those, others, own) if those else examples_in(ex)
            if not found:
                return []
            examples = found
        name = m.group("name") or ""
        if examples and name and any(e["name"] != name for e in examples):
            return []
        return [{"check": "test_file", "path": path, "least": _least(m.group("qty")),
                 "name": name, "examples": examples, "passing": bool(m.group("passing"))}]
    m = _COMMAND.match(t)
    if m:
        return [{"check": "command_exit", "command": " ".join(m.group("cmd").split())}]
    if _MANIFESTS.match(t):
        return [{"check": "manifest_unchanged"}]
    m = _UNMODIFIED.match(t) or _NOT_MODIFY.match(t)
    if m:
        return [{"check": "path_unmodified", "path": m.group("path")}]
    found = examples_in(t)
    if found:
        return [{"check": "examples", "examples": found}]
    return []


# Returns: What the claims check, in a few words each.
def describe(claims: Sequence[Mapping]) -> list[str]:
    out = []
    for c in claims:
        k = c.get("check")
        if k == "file_exists":
            out.append(f"{c['path']} exists in the candidate")
        elif k == "defines":
            sig = "" if c.get("params") is None else "(" + ", ".join(c["params"]) + ")"
            out.append(f"{c['path']} defines {c['name']}{sig}")
        elif k == "test_file":
            out.append(f"{c['path']} has at least {_counted(int(c['least']), 'pytest test')}"
                       + (f" calling {c['name']}" if c.get("name") else "")
                       + (f" asserting {_counted(len(c['examples']), 'example')}" if c.get("examples")
                          else "")
                       + ", passed in Haskap's run")
        elif k == "examples":
            out.append("a passing test asserts " + "; ".join(e["said"] for e in c["examples"]))
        elif k == "command_exit":
            out.append(f"{c['command']} exited 0")
        elif k == "manifest_unchanged":
            out.append("no dependency manifest changed")
        elif k == "path_unmodified":
            out.append(f"{c['path']} is not changed by the diff")
        elif k == "condition":
            out.append(f"if {c['path']} exists: " + "; ".join(describe(c.get("then") or [])))
    return out


# Returns: The test files whose recorded results the claims need.
def test_files(claims: Sequence[Mapping]) -> list[str]:
    out: list[str] = []
    for c in claims:
        if c.get("check") == "test_file" and c["path"] not in out:
            out.append(c["path"])
        for x in test_files(c.get("then") or []) if c.get("check") == "condition" else []:
            if x not in out:
                out.append(x)
    return out


# ---------------------------------------------------------------- reading the candidate

# Returns: The file's text from the tree, or None when it is missing, a link, not a file,
#   outside the tree or larger than 2 MB.
def read(tree: Path, rel: str) -> str | None:
    p = Path(tree) / rel
    try:
        if p.is_symlink() or not p.is_file() or p.stat().st_size > 2 << 20:
            return None
        if not p.resolve().is_relative_to(Path(tree).resolve()):
            return None
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# Returns: True when rel names a file or folder in the tree (a link counts as present).
def _exists(tree: Path, rel: str) -> bool:
    p = Path(tree) / rel.rstrip("/")
    return p.is_symlink() or p.exists()


# Returns: The module-level statements, with those inside if/try/with blocks at module level.
def _module_level(tree: ast.Module) -> list[ast.stmt]:
    out: list[ast.stmt] = []
    todo = list(tree.body)
    while todo:
        n = todo.pop(0)
        out.append(n)
        if isinstance(n, ast.If | ast.With):
            todo += [*n.body, *getattr(n, "orelse", [])]
        elif isinstance(n, ast.Try):
            todo += [*n.body, *n.orelse, *n.finalbody, *(s for h in n.handlers for s in h.body)]
    return out


# Checks that a Python file defines a function or class, with the parameters named.
# Returns: (result, detail): passed, failed (not valid Python, not defined, or it cannot
#   take that many arguments) or inconclusive (bound some other way, or its parameters are
#   named otherwise).
def _defines(src: str, path: str, name: str, params: list[str] | None) -> tuple[str, str]:
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return "failed", f"{path} is not valid Python, so it defines nothing"
    defs, other, lazy = [], False, False
    for n in _module_level(tree):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if n.name == name:
                defs.append(n)
            if n.name == "__getattr__":
                lazy = True
        elif isinstance(n, ast.Assign | ast.AnnAssign | ast.AugAssign):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            if any(isinstance(x, ast.Name) and x.id == name for t in targets for x in ast.walk(t)):
                other = True
        elif isinstance(n, ast.Import | ast.ImportFrom):
            if any((a.asname or a.name.split(".")[0]) == name or a.name == "*" for a in n.names):
                other = True
    if not defs:
        if other or lazy:
            return "inconclusive", f"{path} binds {name} other than by def or class"
        return "failed", f"{path} does not define {name}"
    d = defs[-1]
    if params is None:
        return "passed", f"{path} defines {name} (line {d.lineno})"
    if isinstance(d, ast.ClassDef):
        init = next((x for x in d.body if isinstance(x, ast.FunctionDef) and x.name == "__init__"), None)
        if init is None:
            return ("passed", f"{path} defines class {name} (line {d.lineno})") if not params else (
                "inconclusive", f"{path} defines class {name} without its own __init__")
        a = init.args
        positional = [x.arg for x in [*a.posonlyargs, *a.args]][1:]
        defaults = len(a.defaults)
    else:
        a = d.args
        positional = [x.arg for x in [*a.posonlyargs, *a.args]]
        defaults = len(a.defaults)
    required = len(positional) - defaults
    n = len(params)
    if n < required or (n > len(positional) and a.vararg is None):
        return "failed", (f"{path} defines {name}({', '.join(positional)}), which cannot be "
                          f"called with {_counted(n, 'argument')}")
    if positional[:n] != params[:len(positional[:n])]:
        return "inconclusive", (f"{path} defines {name}({', '.join(positional)}): its "
                                f"parameters are not named {', '.join(params)}")
    return "passed", f"{path} defines {name}({', '.join(positional)}) (line {d.lineno})"


# Returns: {local name: imported name} for names imported into a test module.
def _aliases(tree: ast.Module) -> dict[str, str]:
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                out[a.asname or a.name] = a.name
    return out


# Returns: True when node is a call of name (directly, through an import alias, or as an attribute).
def _calls(node: ast.AST, name: str, aliases: Mapping[str, str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return ((isinstance(f, ast.Name) and (f.id == name or aliases.get(f.id) == name))
            or (isinstance(f, ast.Attribute) and f.attr == name))


# Returns: The literal value of node, or a marker object when it is not a literal.
def _value(node: ast.AST):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return _NOT_LITERAL


_NOT_LITERAL = object()


# Returns: True when stmt is `assert f(args) == want` (either side) for this example, with
#   literal arguments equal to it.
def _asserts(stmt: ast.stmt, ex: Mapping, aliases: Mapping[str, str]) -> bool:
    if not isinstance(stmt, ast.Assert) or not isinstance(stmt.test, ast.Compare):
        return False
    t = stmt.test
    if len(t.ops) != 1 or not isinstance(t.ops[0], ast.Eq):
        return False
    for call, other in ((t.left, t.comparators[0]), (t.comparators[0], t.left)):
        if _calls(call, ex["name"], aliases) and not call.keywords:
            args = [_value(a) for a in call.args]
            want = _value(other)
            if (_NOT_LITERAL not in args and want is not _NOT_LITERAL
                    and args == list(ex["args"]) and type(want) is type(ex["want"])
                    and want == ex["want"]):
                return True
    return False


# The test functions of one parsed test file: (test id, function node).
def _test_functions(path: str, tree: ast.Module) -> list[tuple[str, ast.AST]]:
    out = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith("test"):
            out.append((f"{path}::{n.name}", n))
        elif isinstance(n, ast.ClassDef) and n.name.startswith("Test"):
            out += [(f"{path}::{n.name}::{s.name}", s) for s in n.body
                    if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef) and s.name.startswith("test")]
    return out


# Returns: The ids of the tests in sources that assert the example as a statement of their
#   own body (not inside a loop or branch).
def _asserting(sources: Mapping[str, str], ex: Mapping) -> list[str]:
    out = []
    for rel, src in sources.items():
        try:
            tree = ast.parse(src)
        except (SyntaxError, ValueError):
            continue
        aliases = _aliases(tree)
        out += [tid for tid, fn in _test_functions(rel, tree)
                if any(_asserts(s, ex, aliases) for s in fn.body)]
    return out


# Returns: True when the source holds the example's arguments as literals anywhere.
def _mentions(src: str, ex: Mapping) -> bool:
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return False
    consts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)]
    return all(any(type(c) is type(a) and c == a for c in consts) for a in ex["args"])


# Returns: (result, detail) for the recorded results of tests: passed when all passed;
#   failed when one failed and fail_on_failure; else inconclusive.
def _results(ids: Sequence[str], results: Mapping[str, str], fail_on_failure: bool) -> tuple[str, str]:
    got = {t: results.get(t, "not_run") for t in ids}
    failed = [t for t, r in got.items() if r == "failed"]
    missing = [t for t, r in got.items() if r not in ("passed", "failed")]
    if failed:
        return ("failed" if fail_on_failure else "inconclusive"), \
            f"{len(failed)} of {len(ids)} failed in Haskap's run: " + ", ".join(failed[:4])
    if missing:
        return "inconclusive", (f"{len(missing)} of {len(ids)} have no recorded result "
                                "(not run, skipped or no report)")
    return "passed", f"all {len(ids)} passed in Haskap's pytest run (JUnit report)"


# ---------------------------------------------------------------- one check

# What a check reads.
# tree: the candidate's committed tree (None: not available); changed: the diff's files
# (None: not known); results: test id -> result from Haskap's JUnit reports; sources: test
# files to look in for asserted examples (path -> text; the tree's files named by a claim
# are read from it); commands: recorded command results [{"command", "passed",
# "collected_nothing", "source", "detail"}].
class Inputs:
    def __init__(self, *, tree: Path | None = None, changed: Iterable[str] | None = None,
                 results: Mapping[str, str] | None = None,
                 sources: Mapping[str, str] | None = None,
                 commands: Sequence[Mapping] = (), source: str = "") -> None:
        self.tree = Path(tree) if tree is not None else None
        self.changed = None if changed is None else [str(f).strip("/") for f in changed]
        self.results = dict(results or {})
        self.sources = dict(sources or {})
        self.commands = list(commands or ())
        # Where the tree came from, in words ("candidate tree 312da891cae4").
        self.source = source or "the candidate's tree"


# Returns: The command with "python -m pytest" and "python3 -m pytest" read as "pytest".
def _same_command(a: str) -> str:
    return re.sub(r"^python3?\s+-m\s+pytest\b", "pytest", " ".join(str(a or "").split()))


# Runs one claim.
# Returns: {"check", "result" (passed | failed | inconclusive | not_applicable), "detail",
#   "source"}.
def _one(c: Mapping, inp: Inputs) -> dict:
    k = c["check"]
    out = {"check": k, "result": "inconclusive", "detail": "", "source": inp.source}
    if k in ("file_exists", "defines", "test_file", "condition") and inp.tree is None:
        return {**out, "detail": "the candidate's files are not available"}
    if k == "file_exists":
        ok = _exists(inp.tree, c["path"])
        return {**out, "result": "passed" if ok else "failed",
                "detail": f"{c['path']} {'exists' if ok else 'does not exist'} in the candidate"}
    if k == "defines":
        src = read(inp.tree, c["path"])
        if src is None:
            return {**out, "result": "failed", "detail": f"{c['path']} is not a readable file "
                                                         "in the candidate"}
        r, d = _defines(src, c["path"], c["name"], c.get("params"))
        if r == "passed" and c.get("what") in ("function", "class"):
            tree = ast.parse(src)
            kinds = {type(n) for n in _module_level(tree)
                     if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                     and n.name == c["name"]}
            want = ast.ClassDef if c["what"] == "class" else (ast.FunctionDef, ast.AsyncFunctionDef)
            if not any(issubclass(x, want) for x in kinds):
                r, d = "failed", f"{c['path']} defines {c['name']}, but not as a {c['what']}"
        return {**out, "result": r, "detail": d}
    if k == "test_file":
        return {**out, **_test_file(c, inp)}
    if k == "examples":
        return {**out, "source": "the tests' syntax and Haskap's pytest results",
                **_examples(c["examples"], inp)}
    if k == "command_exit":
        want = _same_command(c["command"])
        rec = [x for x in inp.commands if _same_command(x.get("command", "")) == want]
        if not rec:
            return {**out, "source": "the run's records",
                    "detail": f"no recorded run of {c['command']}"}
        last = rec[-1]
        ok = last.get("passed") is True and not last.get("collected_nothing")
        bad = last.get("passed") is False or bool(last.get("collected_nothing"))
        return {**out, "source": str(last.get("source") or "the run's records"),
                "result": "passed" if ok else "failed" if bad else "inconclusive",
                "detail": (f"{last.get('command')} " + ("exited 0" if ok else
                           "collected no tests" if last.get("collected_nothing") else
                           "failed" if bad else "has no result")
                           + (f" ({last['detail']})" if last.get("detail") else ""))}
    if k in ("manifest_unchanged", "path_unmodified"):
        if inp.changed is None:
            return {**out, "source": "the diff", "detail": "the diff's files are not known"}
        if k == "manifest_unchanged":
            hit = [f for f in inp.changed if PurePosixPath(f).name.lower() in MANIFESTS]
            what = "no dependency manifest changed"
        else:
            p = c["path"].rstrip("/")
            hit = [f for f in inp.changed if f == p or f.startswith(p + "/")]
            what = f"{c['path']} is not changed"
        return {**out, "source": "the diff", "result": "failed" if hit else "passed",
                "detail": (f"the diff changes {', '.join(hit[:6])}" if hit
                           else f"{what} ({_counted(len(inp.changed), 'file')} in the diff)")}
    if k == "condition":
        p = c["path"]
        touched = inp.changed is not None and any(
            f == p.rstrip("/") or f.startswith(p.rstrip("/") + "/") for f in inp.changed)
        if not _exists(inp.tree, p) and inp.changed is not None and not touched:
            return {**out, "result": "not_applicable",
                    "detail": f"{p} does not exist in the candidate and the change does not touch it"}
        if not _exists(inp.tree, p):
            return {**out, "detail": f"{p} is not in the candidate, but the change touches it"}
        return {**out, **combine([_one(x, inp) for x in c.get("then") or []])}
    return {**out, "detail": "no such check"}


# Checks a test_file claim: the file exists and parses, has enough tests, enough of them
# call the named function, each example is asserted, and the tests it counts passed.
def _test_file(c: Mapping, inp: Inputs) -> dict:
    path = c["path"]
    src = read(inp.tree, path)
    if src is None:
        return {"result": "failed", "detail": f"{path} does not exist in the candidate"}
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return {"result": "failed", "detail": f"{path} is not valid Python"}
    tests = _test_functions(path, tree)
    ids = [tid for tid, _fn in tests]
    if len(ids) < c["least"]:
        return {"result": "failed",
                "detail": (f"{path} has {_counted(len(ids), 'pytest test')}; the criterion asks "
                           f"for at least {c['least']}")}
    counted = ids
    said = [f"{path} has {_counted(len(ids), 'pytest test')}"]
    if c.get("name"):
        aliases = _aliases(tree)
        counted = [tid for tid, fn in tests if any(_calls(n, c["name"], aliases) for n in ast.walk(fn))]
        if len(counted) < c["least"]:
            named = any(isinstance(n, ast.Name) and (n.id == c["name"] or aliases.get(n.id) == c["name"])
                        or isinstance(n, ast.Attribute) and n.attr == c["name"]
                        or isinstance(n, ast.alias) and n.name == c["name"] for n in ast.walk(tree))
            return {"result": "inconclusive" if named else "failed",
                    "detail": (f"{_counted(len(counted), 'test')} in {path} "
                               f"call{'s' if len(counted) == 1 else ''} {c['name']}; the criterion "
                               f"asks for at least {c['least']}")}
        said.append(f"{len(counted)} call{'s' if len(counted) == 1 else ''} {c['name']}")
    for ex in c.get("examples") or []:
        hits = _asserting({path: src}, ex)
        if not hits:
            return {"result": "inconclusive" if _mentions(src, ex) else "failed",
                    "detail": f"no test in {path} asserts {ex['said']}"}
        said.append(f"{ex['said']} is asserted in {hits[0].split('::')[-1]}")
        counted = list(dict.fromkeys([*counted, *hits]))
    r, d = _results(counted, inp.results, c.get("passing", False))
    if r != "passed":
        return {"result": r, "detail": "; ".join(said) + f"; its tests: {d}"}
    return {"result": "passed", "detail": "; ".join(said) + f"; {d}"}


# Checks examples: each is asserted by a test whose recorded result is passed.
def _examples(examples: Sequence[Mapping], inp: Inputs) -> dict:
    said, failed = [], []
    for ex in examples:
        hits = _asserting(inp.sources, ex)
        passed = [t for t in hits if inp.results.get(t) == "passed"]
        bad = [t for t in hits if inp.results.get(t) == "failed"]
        if bad:
            failed.append(f"{bad[0]} asserts {ex['said']} and failed")
        elif passed:
            said.append(f"{ex['said']}: asserted by {passed[0]}, which passed")
        else:
            return {"result": "inconclusive",
                    "detail": f"no test with a recorded pass asserts {ex['said']}"}
    if failed:
        return {"result": "failed", "detail": "; ".join(failed)}
    return {"result": "passed", "detail": "; ".join(said) + " (Haskap's pytest run)"}


# Returns: The claims' joint result: failed when one failed, not_applicable when a
#   condition did not hold, passed when every one passed, else inconclusive; detail joins
#   the parts.
def combine(parts: Sequence[Mapping]) -> dict:
    if not parts:
        return {"result": "inconclusive", "detail": "no check applies"}
    results = [p["result"] for p in parts]
    detail = "; ".join(str(p["detail"]) for p in parts if p.get("detail"))
    for r in ("failed", "not_applicable"):
        if r in results:
            return {"result": r, "detail": "; ".join(str(p["detail"]) for p in parts
                                                     if p["result"] == r)}
    return {"result": "passed" if all(r == "passed" for r in results) else "inconclusive",
            "detail": detail}


# Runs a criterion's claims on what Haskap holds.
# Returns: {"result", "detail", "parts" [each claim's result], "source"}.
def run(claims: Sequence[Mapping], inp: Inputs) -> dict:
    parts = [_one(c, inp) for c in claims]
    joined = combine(parts)
    return {**joined, "parts": parts,
            "source": "; ".join(dict.fromkeys(p["source"] for p in parts if p.get("source")))}


# Returns: The evidence entry a completeness row holds for an objective check result
#   (kind "objective"; result passed, failed or no_result; not_applicable is kept as such).
def evidence_entry(claims: Sequence[Mapping], result: Mapping, *, targeted: bool = False) -> dict:
    r = result["result"]
    return {"kind": "objective", "name": NAME, "checks": [c["check"] for c in claims],
            "said": describe(claims), "result": {"inconclusive": "no_result"}.get(r, r),
            "detail": str(result.get("detail") or "")[:600],
            "source": str(result.get("source") or "")[:200], "verified_by": BY,
            **({"targeted": True} if targeted else {})}


# ---------------------------------------------------------------- the targeted check

# Returns: The recorded targeted checks of the run, oldest first ([] when none or unreadable).
def recorded(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [r for r in read_jsonl(Path(run_dir) / RECORD) if isinstance(r, dict)]
    except (OSError, ValueError):
        return []


# The words a runner's reason may start with, which the page says itself.
_NOT_RUN_HEAD = re.compile(r"^the check could not run(?: in the sandbox)?:\s*", re.IGNORECASE)


# Returns: Why the tests of recorded targeted check rec could not run ("" when they ran or
#   it needed none): its "not_run", or for a record made before that field, its "ran" when
#   that is not the "ran <files> ..." of a run; without the leading "the check could not
#   run ...:", which the page says.
def not_run_reason(rec: Mapping) -> str:
    why = str(rec.get("not_run") or "")
    if not why and "not_run" not in rec:
        ran = str(rec.get("ran") or "")
        why = "" if not ran or ran.startswith("ran ") else ran
    return _NOT_RUN_HEAD.sub("", why.strip())


# Returns: The latest recorded targeted check per criterion id of this candidate (its
#   branch, round and candidate id, and commit when given).
def latest_for(run_dir: Path, *, branch: str, round_no, candidate_id: str,
               commit: str = "") -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in recorded(run_dir):
        if (r.get("branch") == branch and r.get("round") == round_no
                and r.get("candidate_id") == candidate_id
                and (not commit or r.get("commit") == commit)):
            out[str(r.get("criterion"))] = r
    return out


# Applies recorded targeted checks to a completeness record (Completeness event fields) of
# the same candidate, replacing the row's earlier objective evidence: a failed check makes
# a criterion failing; a passed one makes it covered (basis objective, or its own basis when
# it was already covered) and a not_applicable one not_applicable, both unless other
# evidence failed it or it is unverified (an acceptance test without a result); an
# inconclusive one adds its evidence and changes nothing. A check of a criterion's linked
# tests (claims [LINKED]) replaces the row's entries of the same tests with the ones it ran:
# failed makes it failing (basis test), passed covered (basis test, verified by
# haskap:tests) unless other evidence failed it or it is unverified, no_result changes
# nothing. A changed row's state and reason are derived again (completeness.evidence_state);
# incomplete, covered and complete are recomputed.
# Inputs: commit is the gated candidate's commit; with none known, nothing is applied.
# Returns: A new record (the input is not changed); the input itself when nothing applies.
def overlay(run_dir: Path, record: Mapping, *, commit: str) -> Mapping:
    if not commit:
        return record
    found = latest_for(run_dir, branch=str(record.get("branch") or ""),
                       round_no=record.get("round"),
                       candidate_id=str(record.get("candidate_id") or ""), commit=commit)
    if not found:
        return record
    from harness.decide.completeness import DONE, VERIFIED_BY, evidence_state

    rows = []
    for c in record.get("criteria") or []:
        t = found.get(str(c.get("id"))) if isinstance(c, Mapping) else None
        if t is None:
            rows.append(c)
            continue
        if LINKED in (t.get("claims") or ()):
            ran = [{**e, "targeted": True, "ts": t.get("ts", "")}
                   for e in t.get("tests") or () if isinstance(e, Mapping)]
            names = {e.get("test") for e in ran}
            ev = [*(e for e in c.get("evidence") or [] if not (
                isinstance(e, Mapping) and e.get("kind") == "test" and e.get("test") in names)),
                  *ran]
            row = {**c, "evidence": ev}
            others_failed = any(isinstance(e, Mapping) and e.get("result") == "failed"
                                and e.get("test") not in names for e in ev)
            if t.get("result") == "failed":
                row.update(status="failing", basis="test", verified_by="")
            elif t.get("result") == "passed" and not others_failed \
                    and c.get("status") != "unverified":
                row.update(status="covered", basis="test", verified_by=VERIFIED_BY["test"])
            state, reason = evidence_state(str(row.get("status") or ""),
                                           str(row.get("basis") or ""), ev)
            rows.append({**row, "state": state, "reason": reason})
            continue
        entry = {**dict(t.get("evidence") or {}), "targeted": True, "ts": t.get("ts", "")}
        if t.get("result") not in ("passed", "failed", "not_applicable"):
            # Inconclusive: shown beside what was there, and nothing changes.
            rows.append({**c, "evidence": [*(c.get("evidence") or []), entry]})
            continue
        ev = [*(e for e in c.get("evidence") or [] if not (isinstance(e, Mapping)
                                                          and e.get("kind") == "objective")), entry]
        row = {**c, "evidence": ev}
        others_failed = any(isinstance(e, Mapping) and e.get("result") == "failed"
                            and e.get("kind") != "objective" for e in ev)
        if t.get("result") == "failed":
            row.update(status="failing", basis="objective", verified_by="")
        elif others_failed or c.get("status") == "unverified":
            pass
        elif t.get("result") == "passed":
            kept = c.get("status") == "covered" and c.get("basis") != "objective"
            row.update(status="covered", basis=c.get("basis") if kept else "objective",
                       verified_by=c.get("verified_by") if kept else BY)
        else:
            row.update(status="not_applicable", basis="objective", verified_by="")
        state, reason = evidence_state(str(row.get("status") or ""),
                                       str(row.get("basis") or ""), ev)
        rows.append({**row, "state": state, "reason": reason})

    incomplete = [str(c.get("id")) for c in rows if c.get("status") not in DONE]
    return {**record, "criteria": rows, "incomplete": incomplete,
            "covered": sum(1 for c in rows if c.get("status") == "covered"),
            "complete": not incomplete}


# Returns: The gated candidate's completeness record (the last of the last gate's branch and
#   round) from the audit records, or None.
def gated_record(audit: Sequence[Mapping]) -> Mapping | None:
    gates = [e for e in audit if e.get("event") == "gate"]
    found = [e for e in audit if e.get("event") == "completeness"
             and (not gates or (e.get("branch") == gates[-1].get("branch")
                                and e.get("round") == gates[-1].get("round")))]
    return found[-1] if found else None


# Returns: [(id, text)] of a completeness record's criteria.
def criteria_texts(record: Mapping) -> list[tuple[str, str]]:
    return [(str(c.get("id")), str(c.get("text") or "")) for c in record.get("criteria") or []
            if isinstance(c, Mapping)]


# Returns: The claims an objective check of row (a completeness criterion row) has: none
#   for a criterion that is not about behaviour (records show those) or whose words match
#   no form.
def claims_for_row(row: Mapping, record: Mapping) -> list[dict]:
    if str(row.get("kind") or "behaviour") != "behaviour":
        return []
    return claims_of(str(row.get("text") or ""), criteria_texts(record), str(row.get("id") or ""))


# Holds the run's targeted-check lock: one targeted check per run at a time.
# Returns: A context manager yielding True when held, False when another check holds it.
@contextlib.contextmanager
def _lock(run_dir: Path):
    path = Path(run_dir) / f".{RECORD}.lock"
    fd = open(path, "a")  # noqa: SIM115 - closed below
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        fd.close()


# Returns: The recorded runs of the test command (build test results are not in the audit
#   record; the completeness record's suite-run evidence says the command and its result).
def _recorded_commands(record: Mapping) -> list[dict]:
    out = []
    for c in record.get("criteria") or []:
        for e in c.get("evidence") or [] if isinstance(c, Mapping) else []:
            if isinstance(e, Mapping) and e.get("kind") == "check" and e.get("name") == \
                    "The project's test suite":
                m = re.search(r"run on the change by the harness: ([^;]+);", str(e.get("detail") or ""))
                if m:
                    out.append({"command": m.group(1).strip(), "passed": e.get("result") == "passed",
                                "collected_nothing": "collected no tests" in str(e.get("detail")),
                                "source": "Haskap's recorded suite run"})
    return out


# The python a targeted check's pytest runs with: the candidate's own environment when the
# run recorded one under Haskap's run environments folder and its bin/python exists, else
# "python".
def _python_for(audit: Sequence[Mapping], candidate_id: str) -> str:
    from harness.runtime import run_python

    try:
        root = run_python.root().resolve()
    except Exception:  # noqa: BLE001 - the plain interpreter then
        return "python"
    envs = [e.get("environment") or {} for e in audit if e.get("event") == "run_python"
            and e.get("candidate_id") == candidate_id]
    for env in reversed(envs):
        p = Path(str(env.get("path") or "")) / "bin" / "python"
        try:
            if p.parent.parent.resolve().is_relative_to(root) and p.exists():
                return str(p)
        except OSError:
            continue
    return "python"


# Returns: True when a criterion row no objective form fits may still be verified by running
#   the tests linked to it (linked_tests): a behaviour criterion the task checks by tests (or
#   names no check for) that only a reviewer's account supports, or nothing does.
def linked_tests_apply(row: Mapping) -> bool:
    return (str(row.get("kind") or "behaviour") == "behaviour"
            and str(row.get("verify_by") or "") in ("tests", "")
            and str(row.get("status") or "") in ("review_only", "uncovered"))


# Returns: Why no targeted check of the run may be recorded now ("" when one may): a
#   publication of the run is running, or an approval is recorded and not finished
#   (harness.github.stages.verification_busy). A result recorded then would change what that
#   approval accepted as not verified, so carrying it out would be refused.
def verification_busy(run_dir: Path) -> str:
    from harness.github import stages

    return stages.verification_busy(Path(run_dir).name)


# Returns: The tests in the candidate's changed test files linked to criterion (cid, text):
#   [{"kind": "test", "test", "link" ("marker" or "terms"), "terms"?, "origin":
#   "candidate"}], the ones that name it (covers:) when any, else the ones that share its
#   terms (completeness.term_links); and the linked tests that only inspect files or names
#   or can skip themselves (decide.test_first.test_kinds), which are no evidence.
# Inputs: sources maps each changed test file (and conftest.py) to its text.
def _linked(cid: str, text: str, sources: Mapping[str, str]) -> tuple[list[dict], list[str]]:
    from harness.decide import completeness as cp
    from harness.decide.test_first import test_kinds

    parsed = {tid: v for rel, src in sources.items() if cp.is_test_file(rel)
              for tid, v in cp.parse_tests(rel, src).items()}
    marked = [{"kind": "test", "test": tid, "link": "marker", "origin": "candidate"}
              for tid, (ids, _body) in sorted(parsed.items()) if cid in ids]
    if not marked:
        unmarked = {tid: body for tid, (ids, body) in parsed.items() if not ids}
        by = cp.term_links([cp.Criterion(cid, cp.criterion_text(text))], unmarked)
        marked = [{"kind": "test", "test": tid, "link": "terms",
                   "terms": list(by[tid][cid])[:8], "origin": "candidate"}
                  for tid in sorted(by) if cid in by[tid]]
    kinds = test_kinds(dict(sources))
    static = [t["test"] for t in marked if (kinds.get(t["test"]) or {}).get("kind") == "static"
              or (kinds.get(t["test"]) or {}).get("skips")]
    return [t for t in marked if t["test"] not in static], static


# The criteria each candidate's changed tests link (linkable), by candidate and criteria.
_LINKABLE: dict[tuple, dict[str, tuple[str, ...]]] = {}
_LINKABLE_LOCK = threading.Lock()


# Returns: {criterion id: the ids of its linked tests, in order} for the rows (completeness
#   rows; only those linked_tests_apply holds for) that a test in the gated candidate's changed
#   test files links to (_linked: it names the criterion or shares its terms, and does more than
#   inspect files or names): the ones Run verification can verify, and the tests it would run.
#   {} when the candidate cannot be read or is not the one checked. Remembered per candidate
#   commit and criteria in this process.
# Inputs: where locates the run's working copy (harness.github.publish.Locations); its
#   checks hold before git reads anything.
# Side effects: Reads the candidate's branch in a clean room (harness.github.cleanroom: git
#   never runs in the working copy); runs nothing of the candidate's.
def linkable(run_dir: Path, rows: Sequence[Mapping], *, where) -> dict[str, tuple[str, ...]]:
    want = tuple((str(r.get("id")), str(r.get("text") or "")) for r in rows
                 if isinstance(r, Mapping) and linked_tests_apply(r))
    if not want:
        return {}
    from harness.decide.completeness import is_test_file
    from harness.github.cleanroom import cleanroom
    from harness.github.cleanroom import git as clean_git
    from harness.github.publish import gated_candidate, not_verified
    from harness.review import tree_binding

    try:
        c = gated_candidate(Path(run_dir), where)
    except Exception:  # noqa: BLE001 - nothing offered
        return {}
    key = (str(c.copy_path), c.branch, c.commit, c.tree, c.base_sha, want)
    with _LINKABLE_LOCK:
        if key in _LINKABLE:
            return _LINKABLE[key]
    try:
        with cleanroom(c.copy_path, c.branch) as (room, tip):
            if not_verified(c, tip, tree_binding.tree_of(room, tip)):
                return {}
            diff = clean_git(room, "diff", "--name-only", "-z", "--no-renames",
                             "--end-of-options", c.base_sha, tip, "--")
            if diff.returncode != 0:
                return {}
            own = {}
            for f in (f for f in diff.stdout.split("\0") if f):
                if is_test_file(f) or f.rsplit("/", 1)[-1] == "conftest.py":
                    blob = clean_git(room, "cat-file", "blob", f"{tip}:{f}")
                    if blob.returncode == 0:
                        own[f] = blob.stdout
    except Exception:  # noqa: BLE001 - nothing offered
        return {}
    out = {cid: tuple(t["test"] for t in tests) for cid, text in want
           for tests in [_linked(cid, text, own)[0] if own else []] if tests}
    with _LINKABLE_LOCK:
        _LINKABLE[key] = out
    return out


# Returns: (result, detail) of a criterion's linked tests in Haskap's run: failed when one
#   failed; passed when every one passed; else no_result (one did not run to a result, or the
#   run wrote no report: why, from note).
def _linked_result(tests: Sequence[Mapping], results: Mapping[str, str], note: str,
                   tip: str) -> tuple[str, str]:
    got = {t["test"]: results.get(t["test"], "not_run") for t in tests}
    where = f"in Haskap's run on candidate {tip[:12]}"
    failed = [t for t, r in got.items() if r == "failed"]
    if failed:
        return "failed", (f"{len(failed)} of {_counted(len(got), 'linked test')} failed {where}: "
                          + ", ".join(failed[:4]))
    if note and not any(r == "passed" for r in got.values()):
        return "no_result", f"the linked tests did not run: {note}"
    missing = [t for t, r in got.items() if r != "passed"]
    if missing:
        return "no_result", (f"{len(missing)} of {_counted(len(got), 'linked test')} "
                             f"{'has' if len(missing) == 1 else 'have'} no result {where} "
                             "(not run, skipped or no report): " + ", ".join(missing[:4]))
    return "passed", ((f"the linked test passed {where}: " if len(got) == 1
                       else f"all {len(got)} linked tests passed {where}: ")
                      + ", ".join(list(got)[:4]))


# Runs the objective check of one criterion on the gated candidate, now (run_targeted_many
#   for that one criterion).
# Returns: {"ok": True, "criterion", "result", "detail", "record"} or run_targeted_many's
#   refusal.
def run_targeted(run_dir: Path, criterion_id: str, *, where, runner, timeout: int = 300) -> dict:
    out = run_targeted_many(run_dir, [criterion_id], where=where, runner=runner,
                            timeout=timeout)
    if not out.get("ok"):
        return out
    one = out["checks"][0]
    return {"ok": True, "criterion": one["criterion"], "result": one["result"],
            "detail": one["detail"], "record": one["record"]}


# Verifies criteria of the gated candidate now, on request, without changing it. A criterion
#   whose words state a checkable fact gets its objective check (claims_of, the test files it
#   names run); any other behaviour criterion that only a reviewer's account or nothing
#   supports (linked_tests_apply) gets its linked tests run: the tests in the change's own
#   test files that name it (covers:) or share its terms, read from this process's own export
#   of the candidate's commit; tests that only inspect files or names are no evidence. One
#   runner call runs every file needed. Nothing is recorded for a criterion none of that
#   applies to.
# Inputs: run_dir is a finished run's record folder; criteria_ids name the criteria ("AC4");
#   where locates its working copy (harness.github.publish.Locations); runner(tree, files,
#   python, timeout) runs the test files on a copy of tree and returns (junit.Report or None,
#   note, the report's bytes); timeout bounds the pytest run in seconds.
# Returns: {"ok": True, "checks": [{"criterion", "result" (passed, failed, inconclusive or
#   not_applicable for an objective check; passed, failed or no_result for linked tests),
#   "detail", "record"}], "refused": [{"criterion", "kind", "error"}] (criteria nothing
#   applies to, when others ran)} or {"ok": False, "error", "kind" (no_check, busy, limit,
#   candidate_changed, unavailable, input), "recovery"}: busy also while a publication of the
#   run runs or an approval is recorded and not finished (verification_busy), checked before
#   and again after the tests ran (then nothing is recorded).
# Side effects: Holds run_dir/.criterion_checks.jsonl.lock while it runs; exports the
#   candidate's commit into a temporary folder (removed after), has runner run the test files
#   (the UI's runner runs them in a sandboxed child, not in this process), keeps the JUnit
#   report under run_dir/criterion-checks/<n>-<criteria>/ and appends one record per
#   criterion to run_dir/criterion_checks.jsonl (never rewriting one). No model calls, no
#   test added; the working copy is only read.
def run_targeted_many(run_dir: Path, criteria_ids: Sequence[str], *, where, runner,
                      timeout: int = 300) -> dict:
    from harness.github.cleanroom import MissingCandidate, cleanroom
    from harness.github.cleanroom import git as clean_git
    from harness.github.publish import gated_candidate, not_verified
    from harness.record.jsonl import read_jsonl
    from harness.runtime import git_ops, protected_fs

    ids = list(dict.fromkeys(str(x or "").strip().upper() for x in criteria_ids or ()))
    if not ids or len(ids) > MAX_TARGETED or any(not re.fullmatch(r"AC\d{1,3}", x) for x in ids):
        return {"ok": False, "error": "name a criterion such as AC4", "kind": "input",
                "recovery": "choose a criterion from the list"}
    try:
        audit = read_jsonl(Path(run_dir) / "audit.jsonl")
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": f"the run's record cannot be read: {exc}",
                "kind": "unavailable", "recovery": "this run cannot be checked"}
    record = gated_record(audit)
    rows = {str(c.get("id")): c for c in (record or {}).get("criteria") or []
            if isinstance(c, Mapping)}
    unknown = [x for x in ids if x not in rows]
    if record is None or unknown:
        return {"ok": False, "error": f"the run has no criterion {(unknown or ids)[0]}",
                "kind": "input", "recovery": "choose a criterion from the list"}
    plans: dict[str, list[dict] | None] = {}
    refused: list[dict] = []
    for cid in ids:
        claims = claims_for_row(rows[cid], record)
        if claims:
            plans[cid] = claims
        elif linked_tests_apply(rows[cid]):
            plans[cid] = None
        else:
            refused.append({"criterion": cid, "kind": "no_check",
                            "error": f"no objective check applies to {cid}: its words state "
                                     "nothing Haskap can check without judgement"})
    if not plans:
        return {"ok": False, "error": refused[0]["error"] if len(ids) == 1 else
                "no check applies to " + ", ".join(ids), "kind": "no_check",
                "recovery": "read its evidence, or accept it as incomplete when you approve"}
    busy = verification_busy(Path(run_dir))
    if busy:
        return {"ok": False, "error": f"{busy}; verifying now would change what it accepted",
                "kind": "busy", "recovery": "wait for it to finish, then verify"}
    if len(recorded(run_dir)) + len(plans) > MAX_TARGETED:
        return {"ok": False, "error": f"this run already has {MAX_TARGETED} targeted checks",
                "kind": "limit", "recovery": "read the recorded results"}
    try:
        c = gated_candidate(Path(run_dir), where)
    except Exception as exc:  # noqa: BLE001 - an answer, not a crash
        return {"ok": False, "error": f"the candidate cannot be read: {exc}",
                "kind": "unavailable", "recovery": "this run cannot be checked; run the task again"}
    with _lock(Path(run_dir)) as held:
        if not held:
            return {"ok": False, "error": "another targeted check of this run is running",
                    "kind": "busy", "recovery": "wait for it to finish, then try again"}
        try:
            with cleanroom(c.copy_path, c.branch) as (room, tip), \
                    protected_fs.temporary_tree("haskap-criterion-check-") as tmp:
                from harness.decide import completeness as cp
                from harness.review import tree_binding

                why = not_verified(c, tip, tree_binding.tree_of(room, tip))
                if why:
                    return {"ok": False, "error": why, "kind": "candidate_changed",
                            "recovery": "the branch no longer holds the checked candidate; run "
                                        "the task again"}
                tree = git_ops.export_tree(room, tip, tmp / "tree")
                diff = clean_git(room, "diff", "--name-only", "-z", "--no-renames",
                                 "--end-of-options", c.base_sha, tip, "--")
                changed = ([f for f in diff.stdout.split("\0") if f]
                           if diff.returncode == 0 else None)
                # The change's own test files (and conftest files), read from this export.
                own = {f: text for f in changed or () if cp.is_test_file(f)
                       or f.rsplit("/", 1)[-1] == "conftest.py"
                       if (text := read(tree, f)) is not None}
                linked: dict[str, list[dict]] = {}
                for cid, claims in list(plans.items()):
                    if claims is not None:
                        continue
                    tests, static = _linked(cid, str(rows[cid].get("text") or ""), own)
                    if tests:
                        linked[cid] = tests
                        continue
                    del plans[cid]
                    refused.append({"criterion": cid, "kind": "no_check", "error": (
                        f"only tests that inspect files or names link to {cid}: their pass "
                        "shows no behaviour" if static else
                        f"no test in the change names {cid} or shares its terms")})
                if not plans:
                    return {"ok": False, "error": "; ".join(r["error"] for r in refused),
                            "kind": "no_check",
                            "recovery": "read its evidence, or accept it as incomplete when you "
                                        "approve; a new test goes through Request changes"}
                files = sorted({f for cl in plans.values() if cl for f in test_files(cl)
                                if read(tree, f) is not None}
                               | {t["test"].split("::", 1)[0] for ts in linked.values()
                                  for t in ts})
                results, ran, sources, not_run, test_run = {}, "", {}, "", {}
                n = len(recorded(run_dir)) + 1
                keep = Path(run_dir) / "criterion-checks" / f"{n}-{'-'.join(plans)[:80]}"
                if files:
                    # Read before the tests run, from this process's own export.
                    sources = {f: read(tree, f) or "" for f in files}
                    from harness.record import check_provenance

                    python = _python_for(audit, c.candidate_id)
                    # What the child runs (completeness.run_marked_tests); its exit status
                    # stays in the child, so it is not recorded.
                    began = check_provenance.now()
                    report, note, raw = runner(tree, files, python, timeout)
                    test_run = cp.marked_provenance(
                        {"argv": cp.marked_argv(python, "<copy>", "<report>", files),
                         "started_at": began, "ended_at": check_provenance.now()},
                        report, check="criterion_check",
                        candidate={"id": c.candidate_id, "commit": tip,
                                   "tree": tree_binding.tree_of(room, tip)},
                        kept_at=str(keep.relative_to(run_dir)) + "/junit.xml")
                    if raw:
                        keep.mkdir(parents=True, exist_ok=True)
                        (keep / "junit.xml").write_bytes(raw)
                    test_ids = [t for f in files for t in cp.parse_tests(f, sources[f])]
                    results = cp.results_from(report, test_ids)
                    ran = note or f"ran {', '.join(files)} with pytest in the run sandbox"
                    # No report: why its tests could not run, said beside the criterion.
                    not_run = note if report is None else ""
                inp = Inputs(tree=tree, changed=changed, results=results,
                             sources=sources,
                             commands=_recorded_commands(record),
                             source=f"candidate tree {tip[:12]}")
                outs = {}
                for cid, claims in plans.items():
                    if claims is not None:
                        outs[cid] = run(claims, inp)
                        continue
                    result, detail = _linked_result(linked[cid], results, not_run, tip)
                    outs[cid] = {"result": result, "detail": detail, "parts": [],
                                 "source": f"candidate tree {tip[:12]}"}
        except MissingCandidate as exc:
            return {"ok": False, "error": f"the candidate branch cannot be read: {exc}",
                    "kind": "unavailable", "recovery": "run the task again"}
        except Exception as exc:  # noqa: BLE001 - an answer, not a crash
            return {"ok": False, "error": f"the check could not run: {type(exc).__name__}: {exc}",
                    "kind": "unavailable", "recovery": "try again; the candidate is unchanged"}
        busy = verification_busy(Path(run_dir))
        if busy:
            return {"ok": False, "error": f"{busy}; the result was not recorded",
                    "kind": "busy", "recovery": "wait for it to finish, then verify again"}
        checks = []
        for cid, claims in plans.items():
            out = outs[cid]
            rec = {"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                   "event": "criterion_check", "criterion": cid,
                   "text": str(rows[cid].get("text") or ""),
                   "branch": str(record.get("branch") or ""), "round": record.get("round"),
                   "candidate_id": str(record.get("candidate_id") or ""), "commit": tip,
                   "claims": [x["check"] for x in claims] if claims else [LINKED],
                   "result": out["result"],
                   "detail": out["detail"][:600], "parts": out["parts"], "ran": ran,
                   "not_run": not_run[:600],
                   "junit": (str(keep.relative_to(run_dir)) + "/junit.xml"
                             if files and (keep / "junit.xml").is_file() else ""),
                   "model_requests": 0, "by": BY,
                   **({"evidence": evidence_entry(claims, out, targeted=True)} if claims else
                      {"evidence": {}, "tests": [{**t, "result": results.get(t["test"], "not_run")}
                                                 for t in linked[cid]]}),
                   # Haskap's run of the criterion's test files (check_provenance); {} when none.
                   "provenance": test_run}
            _append(Path(run_dir), rec)
            checks.append({"criterion": cid, "result": out["result"], "detail": out["detail"],
                           "record": rec})
    return {"ok": True, "checks": checks, "refused": refused}


# Stages a targeted check's tests for a `harness criterion-check` child: a new directory
# runs_root/criterion-check-<hex> (0700) holding a copy of tree and request.json (the test
# files, the interpreter, the timeout).
# Returns: The directory.
def stage(runs_root: Path, tree: Path, files: Sequence[str], python: str, timeout: int) -> Path:
    import secrets
    import shutil

    staged = Path(runs_root) / f"criterion-check-{secrets.token_hex(6)}"
    staged.mkdir(parents=True, mode=0o700)
    shutil.copytree(tree, staged / "tree", symlinks=True)
    (staged / "request.json").write_text(json.dumps(
        {"files": list(files), "python": python, "timeout": int(timeout)}), encoding="utf-8")
    return staged


# Reads what a finished `harness criterion-check` child left in its staged directory.
# Returns: (the JUnit report or None, why there is none, the report's bytes or b""). The
#   report is the candidate's tests' own (trusted as far as junit says).
def collected(staged: Path) -> tuple[object, str, bytes]:
    from harness.decide import junit

    try:
        answer = json.loads((Path(staged) / "answer.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        answer = {}
    path = Path(staged) / "report" / "junit.xml"
    try:
        raw = path.read_bytes() if path.is_file() and not path.is_symlink() else b""
        report = junit.parse_report(path) if raw else None
    except (OSError, junit.MalformedReport):
        raw, report = b"", None
    note = "" if report is not None else str((answer if isinstance(answer, dict) else {})
                                             .get("note") or "the tests wrote no readable report")
    return report, note, raw


# Removes a staged directory (stage), whatever its child left in it.
def unstage(staged: Path) -> None:
    import shutil

    from harness.runtime import protected_fs

    with contextlib.suppress(Exception):
        protected_fs.release_under(Path(staged))
    shutil.rmtree(staged, ignore_errors=True)


# Appends one record line to run_dir/criterion_checks.jsonl and fsyncs it.
def _append(run_dir: Path, rec: Mapping) -> None:
    import os

    fd = os.open(Path(run_dir) / RECORD, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
                 | os.O_CLOEXEC, 0o644)
    try:
        os.write(fd, (json.dumps(rec, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
