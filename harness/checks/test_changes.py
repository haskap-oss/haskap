# harness/checks/test_changes.py
# Purpose: Lists the existing tests a candidate modified or removed, and checks reviewers' analyses of them.
# Used by: harness.agents.sdk_stages, harness.decide.requirement_changes, harness.loop.repair,
#   harness.runtime.newer_base, harness.ui.server,
#   scripts.negative_control.{counterfactual_consistency,run}.
#   Also harness.checks.requirement_changes.
#   Moved from harness.decide.test_changes, kept there as a re-export of this module for the old
#   system until it is deleted.
# A candidate can weaken an existing test instead of fixing the code, and reviewers reading
# the diff can notice and still pass it. So each change to an existing test becomes an
# explicit object: from the base and candidate versions of every test file the diff
# touched, the existing tests modified or removed, with their source before and after. The
# review packet carries that list; the verdict schema asks for one analysis per entry; a
# pass that omits one is incomplete and does not count as approval
# (harness.decide.gate.incomplete_passes). Python test files are compared by AST, so a test
# is a function with its decorators, and a comment or formatting change is not a change
# (a docstring change is). Code outside the test functions (module data a parametrize
# points at, fixtures, helpers, a marked Test* class) is compared as one unit and reported
# as a single <module> entry when it changed in a way that can remove protection; a
# non-Python or unparseable test file, a changed pytest configuration section and a new
# conftest.py are each one <file> entry. Standard library and the domain models only.

from __future__ import annotations

import ast
import configparser
import json
import re
import tomllib
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath

from harness.checks.efficacy import is_test_file
from harness.models import ChangedTest, TestChangeAnalysis

# A source longer than this is cut with a marker. A reviewer reading a
# 2,000-line fixture module as one "changed test" is not reviewing a test.
SOURCE_CAP = 6000


# Returns: The text, cut at SOURCE_CAP characters with a marker saying how much was not shown.
def _clip(text: str) -> str:
    if len(text) <= SOURCE_CAP:
        return text
    return text[:SOURCE_CAP] + f"\n... [{len(text) - SOURCE_CAP} more characters not shown]"


# Returns: True when the name starts with "test".
def _is_test_name(name: str) -> bool:
    return name.startswith("test")


MODULE_ENTRY = "<module>"
FILE_ENTRY = "<file>"


# Returns: True for a test function definition.
def _is_test_fn(node: ast.AST) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _is_test_name(node.name)


# Returns: True for a class named Test*.
def _is_test_class(node: ast.AST) -> bool:
    return isinstance(node, ast.ClassDef) and node.name.startswith("Test")


# One side of a Python test file split into its tests and the rest. `tests` maps a qualified
# name to (source with decorators, AST dump); the residual is everything else (imports,
# module data, fixtures, helpers, and a Test* class that has a decorator, base or non-test
# member; one left with only its tests is dropped). Also: `imports` as (module, name, alias)
# triples, `bound` (top-level names) and `requested` (fixture names existing code asks for).
class Parsed:
    # Errors: SyntaxError or ValueError from ast.parse (the caller handles them).
    def __init__(self, source: str) -> None:
        tree = ast.parse(source)  # SyntaxError / ValueError propagate to the caller
        lines = source.splitlines()

        # Returns: (source lines of a node with its decorators, its AST dump).
        def segment(node: ast.AST) -> tuple[str, str]:
            first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
            last = getattr(node, "end_lineno", node.lineno)
            return "\n".join(lines[first - 1:last]), ast.dump(node)

        self.tests: dict[str, tuple[str, str]] = {}
        rest: list[ast.stmt] = []
        for node in tree.body:
            if _is_test_fn(node):
                self.tests[node.name] = segment(node)
            elif _is_test_class(node):
                kept: list[ast.stmt] = []
                for member in node.body:
                    if _is_test_fn(member):
                        self.tests[f"{node.name}.{member.name}"] = segment(member)
                    else:
                        kept.append(member)
                if kept or node.decorator_list or node.bases or node.keywords:
                    pruned = ast.ClassDef(
                        name=node.name, bases=node.bases, keywords=node.keywords,
                        body=kept or [ast.Expr(value=ast.Constant(value=Ellipsis))],
                        decorator_list=node.decorator_list, type_params=[])
                    rest.append(pruned)
            else:
                rest.append(node)
        # Imports as (module, name, alias) triples, so `import a, b` and
        # `from m import x, y` compare name by name: extending an import to
        # bring in the function a new test calls is an addition.
        self.imports: set[tuple] = set()
        for n in rest:
            if isinstance(n, ast.Import):
                self.imports |= {("", a.name, a.asname) for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                self.imports |= {(f"{'.' * n.level}{n.module or ''}", a.name, a.asname)
                                 for a in n.names}
        # Every name the module binds at top level, and every fixture an
        # existing test or fixture asks for: what an added def could shadow.
        self.bound: set[str] = set(self.tests) | {n.split(".")[0] for n in self.tests}
        for n in rest:
            if isinstance(n, ast.Import | ast.ImportFrom):
                self.bound |= {(a.asname or a.name).split(".")[0] for a in n.names}
            elif isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                self.bound.add(n.name)
            elif isinstance(n, ast.Assign | ast.AnnAssign | ast.AugAssign):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                for t in targets:
                    self.bound |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
        self.requested: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                self.requested |= {a.arg for a in (*n.args.posonlyargs, *n.args.args,
                                                   *n.args.kwonlyargs)}
            elif (isinstance(n, ast.Call) and "usefixtures" in ast.unparse(n.func)):
                self.requested |= {a.value for a in n.args
                                   if isinstance(a, ast.Constant) and isinstance(a.value, str)}
        self.residual_nodes: list[ast.stmt] = [
            n for n in rest if not isinstance(n, ast.Import | ast.ImportFrom)]
        self.residual_shape: tuple[str, ...] = tuple(ast.dump(n) for n in self.residual_nodes)
        self.residual_source: str = ast.unparse(ast.fix_missing_locations(
            ast.Module(body=rest, type_ignores=[])))

    # Returns: True when the code outside the tests changed in a way that can remove protection:
    #   an import removed, any residual statement removed or altered, or an addition that is not
    #   a pure addition (_pure_addition); in a conftest.py any addition counts.
    def residual_changed_from(self, old: Parsed, *, conftest: bool = False) -> bool:
        if old.imports - self.imports:
            return True
        from collections import Counter

        before, after = Counter(old.residual_shape), Counter(self.residual_shape)
        if before - after:
            return True
        added = after - before
        by_shape = {ast.dump(n): n for n in self.residual_nodes}
        if conftest and added:
            return True
        return any(not _pure_addition(by_shape[shape], old) for shape in added)


# Names pytest calls without being asked: xunit setup/teardown at module,
# class and function level, unittest's module hooks, and pytest's plugin hooks.
_IMPLICIT = re.compile(r"^(setup|teardown)(_|$)|^(setUp|tearDown)|^pytest_", re.IGNORECASE)


# Returns: True for @pytest.fixture or @fixture, called or not, without autouse or name=.
def _plain_fixture(decorator: ast.expr) -> bool:
    call = decorator if isinstance(decorator, ast.Call) else None
    target = call.func if call is not None else decorator
    if ast.unparse(target) not in ("pytest.fixture", "fixture"):
        return False
    return call is None or not any(k.arg in ("autouse", "name") for k in call.keywords)


# Returns: True for a new def or class that affects no existing test by existing: not a
#   Test* class, not shadowing a name the module already bound, not an implicitly called name
#   (setup_*, teardown_*, pytest_*), no decorator other than a plain fixture, and not a
#   fixture overriding a name an existing test requests.
def _pure_addition(node: ast.stmt, old: Parsed) -> bool:
    if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
        return False
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return False
    if node.name in old.bound or _IMPLICIT.search(node.name):
        return False
    if not all(_plain_fixture(d) for d in node.decorator_list):
        return False
    return not (node.decorator_list and node.name in old.requested)


# Files whose pytest settings decide which existing tests run.
PYTEST_CONFIG = frozenset({"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"})


# Returns: The part of a configuration file pytest reads, as comparable text ([tool.pytest] of
#   pyproject.toml, all of pytest.ini, [tool:pytest] or [pytest] of setup.cfg or tox.ini);
#   the whole file when it cannot be parsed; "" when absent.
def pytest_section(filename: str, text: str | None) -> str:
    if not text:
        return ""
    try:
        if filename == "pyproject.toml":
            section = tomllib.loads(text).get("tool", {}).get("pytest")
            return json.dumps(section, sort_keys=True, indent=1) if section else ""
        if filename == "pytest.ini":
            return text
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(text)
        name = "tool:pytest" if filename == "setup.cfg" else "pytest"
        return (json.dumps(dict(parser[name]), sort_keys=True, indent=1)
                if parser.has_section(name) else "")
    except (tomllib.TOMLDecodeError, configparser.Error, AttributeError, TypeError):
        return text


# Returns: Parsed(source), or None when it does not parse.
def parse(source: str) -> Parsed | None:
    try:
        return Parsed(source)
    except (SyntaxError, ValueError, RecursionError):
        return None


# Lists the existing tests the candidate modified or removed across `files`.
# Inputs: before(path) gives the base text (None when the file did not exist); after(path) the
#   candidate's (None when deleted).
# Returns: ChangedTest entries: removed or modified test functions, a <module> entry for
#   changed residual code, and <file> entries for a changed pytest config section, a new
#   conftest.py, or a non-Python or unparseable test file. Added tests are not returned (the
#   efficacy check judges them).
def changed_tests(
    *,
    files: Sequence[str],
    before: Callable[[str], str | None],
    after: Callable[[str], str | None],
) -> tuple[ChangedTest, ...]:
    out: list[ChangedTest] = []
    for path in files:
        name = PurePosixPath(path.replace("\\", "/")).name
        if name in PYTEST_CONFIG:
            # Not a test file, but it decides which tests run and how:
            # `addopts = --deselect ...`, `testpaths`, `-p no:...`.
            old_s, new_s = (pytest_section(name, t) for t in (before(path), after(path)))
            if old_s != new_s:
                out.append(ChangedTest(path=path, name=FILE_ENTRY, status="modified",
                                       before=_clip(old_s), after=_clip(new_s)))
            continue
        if not is_test_file(path):
            continue
        old = before(path)
        if old is None:
            new = after(path)
            if name == "conftest.py" and new:
                # A new conftest has no tests of its own, but its fixtures and
                # hooks reach every existing test beneath it.
                out.append(ChangedTest(path=path, name=FILE_ENTRY, status="modified",
                                       before="", after=_clip(new)))
            continue  # otherwise a new file has no existing tests
        new = after(path)
        old_p = parse(old) if path.endswith(".py") else None
        new_p = parse(new) if (new is not None and path.endswith(".py")) else None
        if old_p is None or (new is not None and new_p is None):
            # Not Python, or not parseable on one side: the file is the unit.
            if old != (new or ""):
                out.append(ChangedTest(
                    path=path, name=FILE_ENTRY,
                    status="removed" if new is None else "modified",
                    before=_clip(old), after=_clip(new or ""),
                ))
            continue
        new_fns = new_p.tests if new_p is not None else {}
        for test, (src, shape) in old_p.tests.items():
            if test not in new_fns:
                out.append(ChangedTest(path=path, name=test, status="removed",
                                       before=_clip(src), after=""))
            elif new_fns[test][1] != shape:
                out.append(ChangedTest(path=path, name=test, status="modified",
                                       before=_clip(src), after=_clip(new_fns[test][0])))
        # A deleted file's tests are all reported removed above; its module
        # code went with them and needs no separate entry.
        if new_p is not None and new_p.residual_changed_from(
                old_p, conftest=name == "conftest.py"):
            out.append(ChangedTest(path=path, name=MODULE_ENTRY, status="modified",
                                   before=_clip(old_p.residual_source),
                                   after=_clip(new_p.residual_source)))
    return tuple(out)


# Returns: One spelling of a changed-test id, "path::Class.method", whitespace stripped and
#   pytest's Class::method form converted.
def normalise_test_id(test_id: str) -> str:
    path, sep, name = test_id.strip().partition("::")
    return f"{path.strip()}{sep}{name.strip().replace('::', '.')}" if sep else path.strip()


# Returns: The ids of changed tests the reviewer did not analyse; empty when every one was covered.
def missing_analyses(
    changed: Sequence[ChangedTest], analysed_ids: Sequence[str]
) -> tuple[str, ...]:
    have = {normalise_test_id(a) for a in analysed_ids}
    return tuple(t.id for t in changed if t.id not in have)


# Returns: The ids whose analysis says protection was not preserved, for every analysis
#   submitted (listed or volunteered). A model judgement, never turned into a block.
def lost_protection(analyses: Sequence[TestChangeAnalysis]) -> tuple[str, ...]:
    return tuple(normalise_test_id(a.test_id) for a in analyses if not a.protection_equivalent)


# Returns: The ids of listed changed tests whose analysis claims equivalent protection with an
#   empty equivalent_where: an incomplete answer. Volunteered analyses are not held to it.
def unexplained_equivalence(
    analyses: Sequence[TestChangeAnalysis], listed_ids: Sequence[str]
) -> tuple[str, ...]:
    listed = {normalise_test_id(i) for i in listed_ids}
    return tuple(normalise_test_id(a.test_id) for a in analyses
                 if a.protection_equivalent and not a.equivalent_where.strip()
                 and normalise_test_id(a.test_id) in listed)
