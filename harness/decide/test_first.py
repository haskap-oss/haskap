# harness/decide/test_first.py
# Purpose: Judges by fixed rules whether the test engineer's tests form a test-first contract for each criterion.
# Used by: harness.decide.completeness, harness.specialists.{engine,runners}, harness.ui.{reader,run_graph}.
# The test engineer runs before any builder (harness.specialists.engine); its tests are worth
# writing first only when they fix what the builder must make and check that it behaves.
# This judges its answer and test files with no model call: the interface (when the task
# creates code that does not exist yet, the answer's `contract` defines what the tests use,
# and the builder is told to implement exactly that); behaviour, not presence (test_kinds:
# a test that only inspects files, text, names or modules is static, and one that can skip
# itself is not counted either; a criterion with only such tests is existence_only); and
# "not implemented yet" is never untestable (an entry saying so is refused; a genuinely
# untestable criterion must name the method that checks it). Coverage per criterion is
# behaviour, other_method, suite, or existence_only, not_implemented_yet, uncovered (the
# last three are problems); the number of tests plays no part. Python's ast and the given
# texts only; nothing is run.

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping, Sequence

# Calls that only look at what is there: files and folders, their text and
# bytes, archives' listings, names and modules' presence, and the plain
# operations on what those return. A test whose code calls nothing else runs
# none of the code it is about.
_LOOK = frozenset("""
exists is_file is_dir isfile isdir islink is_symlink getsize getmtime stat lstat access
glob rglob iglob listdir scandir iterdir walk read_text read_bytes open read readline readlines
find_spec import_module __import__ hasattr getattr vars dir isinstance issubclass callable
len sorted reversed set list tuple dict frozenset any all sum min max abs round str int float bool
bytes bytearray repr type id hash ord chr lower upper casefold title strip lstrip rstrip split rsplit
splitlines partition rpartition startswith endswith count find rfind index rindex join replace
format encode decode items keys values get setdefault Path PurePath PurePosixPath PureWindowsPath
dirname basename abspath realpath normpath relpath expanduser resolve relative_to with_suffix
with_name with_stem joinpath absolute as_posix samefile search match fullmatch findall finditer
compile escape loads load safe_load fromstring parse ZipFile namelist infolist getinfo is_zipfile
TarFile is_tarfile getnames getmembers sha256 sha1 sha512 md5 blake2b hexdigest digest update
fspath enumerate zip range map filter print approx raises warns fail deepcopy copy Counter
defaultdict OrderedDict namedtuple splitext getcwd environ fixture parametrize skipif usefixtures
filterwarnings timeout
""".split())  # noqa: SIM905

# What makes a test silent when the code is missing.
_SKIP_CALLS = frozenset({"skip", "importorskip", "xfail"})
_SKIP_MARKS = frozenset({"skip", "skipif", "xfail"})

# An untestable item's cause the harness never accepts, and the words that say
# it whatever cause was chosen: "no application code yet", "not implemented
# yet", "does not exist yet", "once the interface exists", "would be guessing".
NOT_YET = "not_implemented_yet"
_NOT_YET_WORDS = re.compile(
    r"\b(?:not\s+(?:yet\s+)?(?:implemented|written|built|exist(?:s|ing)?|defined|available)\s+yet"
    r"|not\s+yet\s+(?:implemented|written|built|exist(?:s|ing)?|defined|available)"
    r"|(?:has|have|is|are|there\s+is|there\s+are)\s+no\s+(?:\w+\s+){0,3}"
    r"(?:code|application|app|implementation|module|modules|api|interface|entry\s*point|"
    r"launch\s+command|endpoints?|functions?)\s+(?:\w+\s+){0,3}yet"
    r"|(?:does|do)\s+not\s+exist\s+yet|doesn't\s+exist\s+yet|don't\s+exist\s+yet"
    r"|once\s+(?:the|an?)\s+(?:\w+\s+){0,2}(?:interface|api|application|app|code|module|"
    r"implementation|entry\s*point)\s+(?:\w+\s+){0,2}(?:exists?|is\s+(?:written|built|"
    r"implemented|defined))"
    r"|(?:guess(?:es|ed|ing)?|arbitrary)\s+(?:\w+\s+){0,3}(?:interface|api|names?)"
    r"|(?:interface|api|names?)\s+(?:\w+\s+){0,4}(?:would\s+be\s+)?(?:arbitrary|guess(?:ed|work)?))",
    re.IGNORECASE)

ACCEPTED_CAUSES = ("external_dependency", "human_judgement")

# What the test engineer is told beside the task: the rules above, as work.
HOWTO = """\
TEST-FIRST CONTRACT (checked by fixed rules before any builder starts; the number of tests is not counted):
- Interface first. When the task creates code that does not exist yet, decide the interface your tests
  use and list it under `contract`: module and function names with their arguments and results, HTTP
  routes with request and response, the command line, the files the application writes. Use the
  task's own names (its new files and new names) where it gives them; decide the rest yourself. The
  builder is told to implement exactly this contract, and your tests hold it to it.
- A decision a criterion needs (a default, a format, a limit) that the task leaves open: make it, list it
  under `decisions` with the criterion and why, and test it. Never drop a criterion for want of one.
- Test behaviour: each substantive criterion needs a test that runs the code through the contract
  (calls the function, sends the request, runs the command) and checks the observable result. A test
  that only checks that a file, module or name exists, or that a file contains some text, does not
  count as covering a criterion. Say in each test's `behaviour` what it does and what it expects.
- Tests that fail now are expected: the code is not written yet. Import the code under test inside
  each test or a fixture, so each test fails on its own instead of the whole file failing to load.
  Never skip a test or mark it xfail because the code is missing.
- "Not implemented yet" is never a reason for `untestable`. List a criterion there only when it
  genuinely cannot be checked automatically here: `cause` external_dependency (a real account, a
  network service, hardware or software the sandbox does not have) or human_judgement (how
  something looks or reads), and name in `verification` the method that checks it instead (the
  browser acceptance check, a reviewer reading a named file, the person).
"""


# ---------------------------------------------------------------- reading tests

# Returns: The called name of a Call node (its attribute or name), "" for a computed callee.
def _callee(node: ast.Call) -> str:
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""                     # a computed callee (``getattr(m, "f")()``): it runs something


# Returns: The final names of a node's decorators (pytest.mark.skip gives "skip").
def _decorator_names(node) -> set[str]:
    out = set()
    for d in getattr(node, "decorator_list", []):
        target = d.func if isinstance(d, ast.Call) else d
        if isinstance(target, ast.Attribute):
            out.add(target.attr)
        elif isinstance(target, ast.Name):
            out.add(target.id)
    return out


# Returns: The module-level functions (helpers and fixtures) by name across the trees, first one kept.
def _functions(trees: Iterable[ast.Module]) -> dict[str, ast.AST]:
    out: dict[str, ast.AST] = {}
    for tree in trees:
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                out.setdefault(node.name, node)
    return out


# Returns: `start` and the helpers, fixtures and self/cls methods it uses, transitively.
def _reach(start: ast.AST, helpers: Mapping[str, ast.AST], methods: Mapping[str, ast.AST]) -> list[ast.AST]:
    seen: set[int] = set()
    todo, out = [start], []
    while todo:
        node = todo.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        out.append(node)
        args = getattr(node, "args", None)
        names = {a.arg for a in getattr(args, "args", [])} if args is not None else set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                names.add(sub.id)
            elif (isinstance(sub, ast.Attribute) and isinstance(sub.value, ast.Name)
                  and sub.value.id in ("self", "cls") and sub.attr in methods):
                todo.append(methods[sub.attr])
        todo.extend(helpers[n] for n in names if n in helpers and helpers[n] is not start)
    return out


# Classifies every test in the given Python test files (path -> text).
# Returns: {test id: {"kind": "behaviour" | "static", "skips": bool, "calls": [...]}} where
#   calls are the names it calls beyond looking. Helpers and fixtures in the same files and in
#   conftest.py count as the test's own code; a class's setup methods are included. A file that
#   does not parse has no tests.
def test_kinds(sources: Mapping[str, str]) -> dict[str, dict]:
    from harness.decide.completeness import collected_classes

    trees: dict[str, ast.Module] = {}
    for path, text in sources.items():
        if not path.endswith(".py"):
            continue
        try:
            trees[path] = ast.parse(text)
        except (SyntaxError, ValueError):
            continue
    out: dict[str, dict] = {}
    for path, tree in trees.items():
        # This file's own helpers first, then the conftest files' fixtures.
        helpers = {**_functions(t for p, t in trees.items() if p.rsplit("/", 1)[-1] == "conftest.py"),
                   **_functions([tree])}
        classes = collected_classes(tree)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test"):
                out[f"{path}::{node.name}"] = _judge(node, helpers, {}, set())
            elif isinstance(node, ast.ClassDef) and node.name in classes:
                methods = {m.name: m for m in node.body
                           if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)}
                setup = [methods[n] for n in ("setup_method", "setup", "setUp", "setup_class",
                                              "setUpClass") if n in methods]
                for m in methods.values():
                    if m.name.startswith("test"):
                        out[f"{path}::{node.name}::{m.name}"] = _judge(
                            m, helpers, methods, _decorator_names(node), extra=setup)
    return out


# Returns: One test's {"kind", "skips", "calls"}: behaviour when the test, its setup methods or
#   anything they reach calls a name outside _LOOK (own helpers are judged by their bodies;
#   unittest's self.assert* and self.fail* count as assert statements);
#   skips when a skip call or a skip or xfail mark (its own or its class's) is present; at most
#   8 call names kept.
def _judge(test, helpers, methods, outer_marks: set[str], extra: Sequence[ast.AST] = ()) -> dict:
    nodes = [n for start in (test, *extra) for n in _reach(start, helpers, methods)]
    calls: list[str] = []
    skips = bool((_decorator_names(test) | outer_marks) & _SKIP_MARKS)
    for node in nodes:
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Call):
                continue
            name = _callee(sub)
            if name in _SKIP_CALLS:
                skips = True
            elif ((isinstance(sub.func, ast.Name) and name in helpers)
                  or (isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name)
                      and sub.func.value.id in ("self", "cls") and name in methods)):
                continue          # its own helper: judged by its body (in ``nodes``)
            elif (isinstance(sub.func, ast.Attribute) and isinstance(sub.func.value, ast.Name)
                  and sub.func.value.id == "self" and name.startswith(("assert", "fail"))):
                continue          # unittest's self.assertEqual: an assert statement, not a call
            elif name not in _LOOK and name not in calls:
                calls.append(name or "(computed)")
    return {"kind": "behaviour" if calls else "static", "skips": skips, "calls": calls[:8]}


# ---------------------------------------------------------------- the answer

# Returns: True when the task creates code that does not exist yet (new non-test, non-document
#   files, or new symbols): its tests are then written against an interface the test engineer defines.
def needs_contract(ticket) -> bool:
    from harness.decide.completeness import is_test_file

    files = [f for f in (getattr(ticket, "new_files", ()) or ()) if isinstance(f, str)]
    code = [f for f in files if not is_test_file(f) and not f.rsplit("/", 1)[-1].startswith("conftest")
            and not f.lower().endswith((".md", ".txt", ".rst"))]
    return bool(code or [s for s in (getattr(ticket, "new_symbols", ()) or ()) if str(s).strip()])


# Returns: Why an untestable entry is not accepted, or "" when it is: "not implemented yet"
#   (as the cause or in its words) is never a reason; an entry with a cause must use one of
#   ACCEPTED_CAUSES and name its verification method; an entry without a cause key is held only
#   to the first rule.
def untestable_refusal(item: Mapping) -> str:
    cause = str(item.get("cause") or "")
    reason = str(item.get("reason") or "")
    if cause == NOT_YET or _NOT_YET_WORDS.search(reason) or _NOT_YET_WORDS.search(
            str(item.get("item") or "")):
        return ("not implemented yet: that is what a test written first is for; define the "
                "interface and write a test that fails until the builder implements it")
    if "cause" not in item:
        return ""
    if cause not in ACCEPTED_CAUSES:
        return f"its cause {cause!r} is not one that keeps a criterion from being tested"
    if not str(item.get("verification") or "").strip():
        return "it names no method that verifies it instead"
    return ""


# Returns: The criterion ids ("AC<n>") written in the text.
def _ids(text: str) -> set[str]:
    return {f"AC{int(n)}" for n in re.findall(r"AC\s*(\d+)", text or "", re.IGNORECASE)}


# Computes the coverage of the ticket's criteria by the test engineer's work.
# Inputs: files are the test files it added (path -> text); answer is its answer as a dict
#   (AcceptanceTestsOut) or None. Tests are linked to criteria by the ids they name
#   (completeness.parse_tests), else by shared terms (completeness.term_links).
# Returns: {"criteria": [{id, status, tests, behaviour, method, note}], "problems",
#   "contract_required", "tests": {test id: kind or "skips"}}. A missing contract is a problem
#   only when the task needs one and an answer was given; every linked test that can skip
#   itself is a problem.
def assess(ticket, files: Mapping[str, str], answer: Mapping | None) -> dict:
    from harness.decide.completeness import (
        criteria_of,
        parse_tests,
        suite_criteria,
        term_links,
    )

    answer = dict(answer or {})
    criteria, _source = criteria_of(ticket)
    kinds = test_kinds(files)
    named: dict[str, set[str]] = {}
    unmarked: dict[str, str] = {}
    for rel, text in files.items():
        for tid, (ids, body) in parse_tests(rel, text).items():
            if ids:
                named[tid] = set(ids)
            else:
                unmarked[tid] = body
    for tid, by in term_links(criteria, unmarked).items():
        named.setdefault(tid, set()).update(by)
    declared = {str(t.get("test_id") or ""): t for t in answer.get("tests") or [] if isinstance(t, Mapping)}
    suite = set(suite_criteria(criteria))
    untestable = [u for u in answer.get("untestable") or [] if isinstance(u, Mapping)]
    problems: list[str] = []
    rows: list[dict] = []
    for c in criteria:
        tests = sorted(t for t, ids in named.items() if c.id in ids)
        good = [t for t in tests if kinds.get(t, {}).get("kind") == "behaviour"
                and not kinds.get(t, {}).get("skips")]
        mine = [u for u in untestable if c.id in _ids(str(u.get("item") or ""))]
        accepted = [u for u in mine if not untestable_refusal(u)]
        refused = [untestable_refusal(u) for u in mine if untestable_refusal(u)]
        row = {"id": c.id, "status": "", "tests": tests,
               "behaviour": [str((declared.get(t) or {}).get("behaviour") or "")[:300] for t in good],
               "method": "", "note": ""}
        if good:
            row["status"] = "behaviour"
        elif accepted:
            row["status"], row["method"] = "other_method", str(accepted[0].get("verification") or "")[:300]
        elif c.id in suite:
            row["status"] = "suite"
        elif refused and any(r.startswith("not implemented yet") for r in refused):
            row["status"], row["note"] = NOT_YET, f"listed as untestable: {refused[0]}"
            problems.append(f"{c.id} was listed as untestable because the code does not exist yet; "
                            "that is not accepted: write a test against the interface that fails "
                            "until the builder implements it")
        elif tests:
            weak = ", ".join(t.split("::")[-1] for t in tests[:4])
            why = ("can skip itself" if all(kinds.get(t, {}).get("skips") for t in tests)
                   else "only check that files or names exist or contain text")
            row["status"], row["note"] = "existence_only", f"its tests ({weak}) {why}"
            problems.append(f"{c.id} is covered only by tests that {why} ({weak}); test the "
                            "behaviour it states through the interface")
        else:
            row["status"] = "uncovered"
            row["note"] = refused[0] if refused else "no test names it"
            problems.append(f"{c.id} has no test that names it"
                            + (f", and its untestable entry was not accepted: {refused[0]}"
                               if refused else "; name it in a test (`# covers: " + c.id + "`)"))
        rows.append(row)
    required = needs_contract(ticket)
    contract = [x for x in answer.get("contract") or [] if isinstance(x, Mapping)]
    if required and not contract and answer:
        problems.insert(0, "the task creates code that does not exist yet, and no interface "
                           "contract was given: list under `contract` the modules and functions, "
                           "routes or commands your tests use")
    for tid, k in kinds.items():
        if k.get("skips") and tid in named:
            problems.append(f"{tid.split('::')[-1]} can skip itself; a test written first must "
                            "fail, not skip, while the code is missing")
    return {"criteria": rows, "problems": problems, "contract_required": required,
            "tests": {t: ("skips" if k.get("skips") else k["kind"]) for t, k in kinds.items()}}


# Returns: The interface contract and the decisions made for open criteria, as the builders are given them.
def contract_text(contract: Sequence[Mapping], decisions: Sequence[Mapping]) -> str:
    lines = []
    if contract:
        lines.append("INTERFACE CONTRACT (defined by the test engineer before building; implement "
                     "exactly these names and shapes: the acceptance tests use them):")
        for x in contract:
            sig = str(x.get("signature") or "").strip()
            crit = ", ".join(str(c) for c in x.get("criteria") or [])
            lines.append(f"- [{x.get('surface') or x.get('kind') or 'other'}] {x.get('name')}" + (f" -- {sig}" if sig else "")
                         + (f": {x.get('behaviour')}" if x.get("behaviour") else "")
                         + (f" ({crit})" if crit else ""))
    if decisions:
        lines.append("DECISIONS MADE FOR CRITERIA THE TASK LEFT OPEN (recorded with the tests; "
                     "implement them):")
        for d in decisions:
            lines.append(f"- {d.get('criterion')}: {d.get('question')} -> {d.get('decision')}")
    return "\n".join(lines)


# Returns: assess's findings for the record of a send-back: {"criteria": each criterion not
#   tested by behaviour with the problems naming it, "general": the problems naming no criterion}.
def sent_back(review: Mapping) -> dict:
    rows = [r for r in review.get("criteria") or []
            if r.get("status") in ("existence_only", NOT_YET, "uncovered")]
    problems = [str(p) for p in review.get("problems") or []]
    named: set[int] = set()
    out = []
    for r in rows:
        cid = str(r.get("id") or "")
        mine = [i for i, p in enumerate(problems) if cid and p.startswith(cid + " ")]
        named.update(mine)
        out.append({"id": cid, "status": str(r.get("status") or ""), "note": str(r.get("note") or ""),
                    "tests": list(r.get("tests") or [])[:8], "problems": [problems[i] for i in mine]})
    return {"criteria": out, "general": [p for i, p in enumerate(problems) if i not in named]}


# Returns: The coverage in one line, by criteria (never by test count); "" when none was recorded.
def summary(coverage: Sequence[Mapping]) -> str:
    if not coverage:
        return ""
    by: dict[str, list[str]] = {}
    for c in coverage:
        by.setdefault(str(c.get("status") or ""), []).append(str(c.get("id") or ""))
    ok = len(by.get("behaviour", [])) + len(by.get("suite", []))
    out = f"behaviour tested for {ok} of {len(coverage)} criteria"
    if by.get("other_method"):
        out += f", {len(by['other_method'])} verified another way"
    weak = [i for s in ("existence_only", NOT_YET, "uncovered") for i in by.get(s, [])]
    if weak:
        out += f"; not tested by behaviour: {', '.join(weak[:8])}" + ("…" if len(weak) > 8 else "")
    return out
