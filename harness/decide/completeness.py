# harness/decide/completeness.py
# Purpose: Decides, criterion by criterion, whether the selected candidate delivered the task's acceptance criteria.
# Used by: harness.agents.{sdk_stages,spec}, harness.cli, harness.decide.{criteria_plan,
#   criterion_checks,research_acceptance,test_first,ticket_gate}, harness.loop.{engine,judge,repair},
#   harness.pipeline, harness.specialists.{engine,runners,selector_fix},
#   harness.ui.{completeness_view,evidence_view,server,specialist_scope}.
# The criteria are the ticket's numbered list (Ticket.acceptance_criteria: AC1, AC2, ...);
# a ticket without one has its definition of done split by a fixed rule
# (split_definition). Each criterion is linked to evidence mechanically. Tests: a test
# names a criterion in its own source ("covers: AC2" in a comment or docstring in or
# directly above it, or in its class's or module's docstring, or "ac2" as a word of its
# name), or, naming none, shares the criterion's distinctive terms (LINK_RULE); whether it
# passed is read from the JUnit report of Haskap's own run of it on the candidate, never
# from an agent's account. Checks: a browser check's recorded assertions, or for a
# criterion that is the whole suite passing (suite_rule) Haskap's own suite run
# (SUITE_CHECK). Execution records: how the work was carried out or that a protected input
# stayed unchanged, from the run's records (harness.decide.execution_evidence,
# EXECUTION_RULE, classified by harness.decide.criterion_kind). Reviews: a reviewer's pass
# listing it under criteria_verified, which alone never shows it met (review_only).
# Objective checks: a criterion whose whole text states a checkable fact (a file exists, a
# module defines a function, a test file holds tests asserting named examples, a command
# exits 0, a path is unchanged) is checked from the candidate's tree, the diff and the
# recorded test results (harness.decide.criterion_checks, kind "objective"); a criterion
# stating a CAD fact (a part count, a size, a hole, a clearance) is checked by Haskap's CAD
# check of the candidate's own commit (harness.cad.check, kind "objective" too). A criterion
# the CAD check hands to the CAD Reviewer (to_reviewer: it cannot tell the frame or the
# feature meant) or that
# the builder disputes (disputed) is covered only by the CAD Reviewer's statement in its 3D
# review (basis cad_review) or, for a dispute no CAD review decides, by the person on Approve
# (basis dispute): reviewer-supported either way, never verified. A criterion stated as
# cad_check only is shown by the CAD check alone: tests naming it are kept and not counted.
# Statuses: failing (a test, check, objective check or execution record naming it failed);
# unverified (an acceptance test naming it did not run to a result on this candidate);
# not_applicable (its stated condition does not hold on the candidate); covered (a passing
# non-static test, check, record or objective check shows it and none of those holds; for a
# process or protected-input criterion, every part shown); review_only; uncovered.
# Each row also carries its evidence state and a reason (fields state and reason, from
# evidence_state; one of STATES), the one the run page and approval show: verified_by_check
# only with a passed objective check, never from a reviewer's account.
# Report.blocking (failing or unverified) and Report.required_failed (also an acceptance
# test naming no criterion that failed or has no result) fail the gate's acceptance check
# (harness.decide.acceptance_gate). Criteria otherwise not all shown met leave the run
# waiting for the person, who may accept it as incomplete. No model calls; `assess` reads
# only its inputs, and `evaluate_run` also runs the tests on a confined copy of the
# candidate and reads the run's records.

from __future__ import annotations

import ast
import contextlib
import contextvars
import re
import shutil
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from harness.decide import junit

Status = Literal["covered", "failing", "unverified", "review_only", "uncovered", "not_applicable"]
# The statuses that leave nothing for a person to accept: every other one is incomplete.
DONE = ("covered", "not_applicable")
# Who verified a covered criterion, by its basis (the work ledger's
# ``verified.by``): a reviewer's account never verifies one.
VERIFIED_BY = {"test": "haskap:tests", "check": "haskap:measure", "execution": "haskap:records",
               "objective": "haskap:check", "cad_review": "cad-reviewer", "dispute": "person"}


# Returns: Who verified a covered criterion: the passed checks' own `verified_by` where they
#   state one (joined), else the basis's VERIFIED_BY entry.
def _credited(basis: str, evidence: Sequence[Mapping]) -> str:
    if basis == "check":
        who = [str(e["verified_by"]) for e in evidence
               if e.get("kind") == "check" and e.get("result") == "passed" and e.get("verified_by")]
        if who:
            return "; ".join(dict.fromkeys(who))
    return VERIFIED_BY.get(basis, "")
# Why a criterion the task states only a person can judge (review_only) is left to the person.
PERSON_JUDGES = ("Judged by you on Approve: the task states only a person's judgement shows it, "
                 "so no test, record or reviewer is asked to")
# Process aspects Haskap has a record rule for (harness.decide.criterion_kind).
RULED_ASPECTS = frozenset({"delegation", "review", "replication", "dependencies", "cad_review"})


# One acceptance criterion: its id ("AC<n>") and text.
@dataclass(frozen=True)
class Criterion:
    id: str
    text: str


# ---------------------------------------------------------------- criteria

# A list item: "- x", "* x", "• x", "1. x", "2) x", "(a) x", "a) x".
_ITEM = re.compile(r"^\s*(?:[-*+•]|\d{1,3}[.)]|\(?[a-zA-Z]\))\s+(?P<body>\S.*)$")
# A sentence ends at . ! ? before a capital, a digit or an opening quote or
# bracket (so "e.g. foo" and "v1.2" stay whole), or at a semicolon.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9`\"'(\[])|;\s+")
# Items numbered or lettered on one line: "1. x 2. y", "1) x 2) y", "(1) x",
# "(a) x (b) y", "a) x b) y", "a. x b. y". One style per line, counting from 1
# (or a) without gaps, each marker after a space; the first at the start of
# the line or after a colon. "v1.2", "e.g." and a lone "2." are not markers.
_INLINE_STYLES = tuple(
    (re.compile(r"(?:^|(?<=[\s:;]))" + pat + r"\s+(?=\S)"), num)
    for pat, num in ((r"\((\d{1,2})\)", int), (r"(\d{1,2})\.", int), (r"(\d{1,2})\)", int),
                     (r"\(([a-z])\)", lambda c: ord(c) - 96), (r"([a-z])\.", lambda c: ord(c) - 96),
                     (r"([a-z])\)", lambda c: ord(c) - 96)))


# Returns: (introduction, items) for a line holding two or more items numbered or lettered
#   in one style counting from 1 (or a) without gaps, the first at the start of the line or
#   after a colon; None otherwise.
def _inline_items(line: str) -> tuple[str, list[str]] | None:
    for rx, num in _INLINE_STYLES:
        picks, want = [], 1
        for m in rx.finditer(line):
            if num(m.group(1)) != want:
                continue
            if want == 1 and line[:m.start()].strip() and not line[:m.start()].rstrip().endswith(":"):
                continue
            picks.append(m)
            want += 1
        if len(picks) >= 2:
            ends = [m.start() for m in picks[1:]] + [len(line)]
            items = [line[m.end():end].strip() for m, end in zip(picks, ends, strict=True)]
            return line[:picks[0].start()].strip(), [i for i in items if i]
    return None


# Splits a definition of done into criteria by a fixed rule: a list gives one criterion per
#   item (an indented line continues the item above, inline-enumerated items count as
#   items), and a paragraph beside the list is a criterion unless it introduces the list
#   (ends with ":"); without a list, each sentence is a criterion.
# Returns: The criteria texts; the same text always gives the same criteria.
def split_definition(text: str) -> tuple[str, ...]:
    pieces: list[tuple[str, str]] = []          # (kind, text) in document order
    open_item = False
    for line in (text or "").splitlines():
        if not line.strip():
            open_item = False
            if pieces and pieces[-1][0] == "para":
                pieces.append(("break", ""))
            continue
        inline = _inline_items(line)
        if inline:
            intro, found = inline
            if intro:
                pieces.append(("para", intro))
            pieces.extend(("item", x) for x in found)
            open_item = True
            continue
        m = _ITEM.match(line)
        if m:
            pieces.append(("item", m.group("body").strip()))
            open_item = True
        elif open_item and line[:1].isspace():
            kind, body = pieces[-1]
            pieces[-1] = (kind, f"{body} {line.strip()}")
        elif pieces and pieces[-1][0] == "para":
            open_item = False
            pieces[-1] = ("para", f"{pieces[-1][1]} {line.strip()}")
        else:
            open_item = False
            pieces.append(("para", line.strip()))
    pieces = [p for p in pieces if p[0] != "break"]
    if any(kind == "item" for kind, _ in pieces):
        out = [body for kind, body in pieces
               if kind == "item" or not body.rstrip().endswith(":")]
    else:
        out = [s for _, body in pieces for s in _SENTENCE_END.split(body)]
    return tuple(c.strip() for c in out if re.search(r"\w", c or ""))


# A criterion's own "AC2:" label, as a planner sometimes writes it into the
# text; the id is its position, so the label is dropped (every repeat of it,
# so "- AC2: AC2: ..." loses both).
_LABEL = re.compile(r"^(?:\s*AC\s*\d+\s*[:.)-]\s*)+", re.IGNORECASE)


# Returns: A criterion's text without any leading "ACn:" labels.
def criterion_text(raw: str) -> str:
    return _LABEL.sub("", str(raw or "")).strip()


# Returns: (the ticket's criteria with ids AC1.., source) where source is "listed" (recorded
#   with the ticket) or "definition_of_done" (split from it when none is listed).
def criteria_of(ticket) -> tuple[tuple[Criterion, ...], str]:
    listed = [criterion_text(c) for c in (getattr(ticket, "acceptance_criteria", ()) or ())
              if isinstance(c, str) and criterion_text(c)]
    source = "listed"
    if not listed:
        listed, source = list(split_definition(getattr(ticket, "definition_of_done", "") or "")), \
            "definition_of_done"
    return tuple(Criterion(f"AC{i}", c) for i, c in enumerate(listed, 1)), source


# ---------------------------------------------------------------- markers

# What agents are told beside the criteria, so a test names what it checks.
CRITERIA_HOWTO = ("A test that checks a criterion names it in its own source, in a comment "
                  "or docstring in or directly above the test: `# covers: AC2` (or "
                  "`covers: AC1, AC3`). Haskap reads those names and the test results, and "
                  "checks a criterion that states a checkable fact (a file, a function, the "
                  "tests in a named file, a command) itself, to show which criteria the "
                  "change delivered. A reviewer's account never shows a criterion met: a "
                  "criterion that no passing test, check or record shows is reported to the "
                  "person as reviewer-supported only or unverified.")

# "covers: AC2", "Covers AC1, AC3", "covers: AC1 and AC2".
_MARK = re.compile(r"\bcovers?\b\s*:?\s*(?P<ids>AC\s*\d+(?:\s*(?:,|/|&|\band\b)?\s*AC\s*\d+)*)",
                   re.IGNORECASE)
_ID = re.compile(r"AC\s*(\d+)", re.IGNORECASE)
# "ac2" as a word of a test's or class's name: test_ac2_x, TestAC2, test_x_ac12.
_NAME_ID = re.compile(r"(?:^|_|(?<=[a-z])(?=AC))ac(\d+)(?=_|$|[A-Z])", re.IGNORECASE)


# Returns: The criterion ids a "covers: ..." marker in the text names.
def _ids_in(text: str) -> set[str]:
    return {f"AC{int(n)}" for m in _MARK.finditer(text or "")
            for n in _ID.findall(m.group("ids"))}


# Returns: The criterion ids written as a word of a test's or class's name (test_ac2_x, TestAC2).
def _ids_in_name(name: str) -> set[str]:
    return {f"AC{int(n)}" for n in _NAME_ID.findall(name or "")}


# Returns: The comment lines directly above 1-based line `first`.
def _comments_above(lines: list[str], first: int) -> str:
    out = []
    i = first - 2
    while i >= 0 and lines[i].lstrip().startswith("#"):
        out.append(lines[i])
        i -= 1
    return "\n".join(reversed(out))


# Returns: A definition's source with its decorators and the comments directly above it.
def _span(node: ast.AST, lines: list[str]) -> str:
    first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
    end = getattr(node, "end_lineno", None) or node.lineno
    return _comments_above(lines, first) + "\n" + "\n".join(lines[first - 1:end])


# Parses one test file of the project under test.
# Returns: The names of the module's top-level classes pytest collects tests from: a Test*
#   name, or a unittest test case by any name (a base named *TestCase, such as
#   unittest.TestCase or IsolatedAsyncioTestCase, or one of this module's own test cases).
def collected_classes(tree: ast.Module) -> set[str]:
    cases: set[str] = set()
    out: set[str] = set()
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = [b.attr if isinstance(b, ast.Attribute) else getattr(b, "id", "")
                 for b in node.bases]
        if any(b.endswith("TestCase") or b in cases for b in bases):
            cases.add(node.name)
            out.add(node.name)
        elif node.name.startswith("Test"):
            out.add(node.name)
    return out


# Returns: {test id: (criteria it names, its text)} for every top-level test function and
#   every test method of a class pytest collects (a Test* class, or a unittest test case by
#   any name), with pytest ids (path::test or path::Class::test).
#   Names come from the module docstring, the class docstring and comments above, the
#   test's span and its name; the text is what term linking reads. {} for a file that does
#   not parse.
def parse_tests(path: str, source: str) -> dict[str, tuple[set[str], str]]:
    if PurePosixPath(path).suffix != ".py":
        # Non-Python acceptance is a required file-level check. Never silently
        # discard an unsupported language or guess individual JavaScript test ids.
        return {f"{path}::__haskap_file__": (_ids_in(source), source)}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    lines = source.splitlines()
    module_ids = _ids_in(ast.get_docstring(tree) or "")
    out: dict[str, tuple[set[str], str]] = {}

    # Returns: True for a function whose name starts with "test".
    def is_test(n: ast.AST) -> bool:
        return isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith("test")

    classes = collected_classes(tree)

    for node in tree.body:
        if is_test(node):
            span = _span(node, lines)
            out[f"{path}::{node.name}"] = (
                module_ids | _ids_in(span) | _ids_in_name(node.name), f"{node.name}\n{span}")
        elif isinstance(node, ast.ClassDef) and node.name in classes:
            doc = ast.get_docstring(node) or ""
            cls_ids = (module_ids | _ids_in(doc)
                       | _ids_in(_comments_above(lines, min([node.lineno, *(
                           d.lineno for d in node.decorator_list)])))
                       | _ids_in_name(node.name))
            for sub in node.body:
                if is_test(sub):
                    span = _span(sub, lines)
                    out[f"{path}::{node.name}::{sub.name}"] = (
                        cls_ids | _ids_in(span) | _ids_in_name(sub.name),
                        f"{node.name} {sub.name}\n{doc}\n{span}")
    return out


# ---------------------------------------------------------------- linking by shared terms

LINK_RULE = ("A test counts for a criterion when it names it (\"covers: AC2\"), or, when it "
             "names none, when its name, docstring or code shares the criterion's distinctive "
             "terms: at least two of its code names, file names, quoted text and numbers of two "
             "or more digits, one of them not a number, or its only code name, file name or "
             "quoted text; or when the test's name has at least three of the criterion's words "
             "and most (60%) of them. A criterion that the existing tests or the test suite pass counts the "
             "project's test run. A check counts when its recorded results name the criterion; "
             "a review counts as the reviewer's account only, and never shows a criterion met "
             "on its own.")

EXECUTION_RULE = ("A criterion counts the run's execution records only when the approved plan "
                  "requires delegation (its workflow's delegation requirement) and the criterion "
                  "itself states a delegation requirement: it names delegation (delegate, "
                  "delegated, delegation) or a nested lead. Both must hold; shared words alone "
                  "never link a criterion to them. They count as passed when every delegation "
                  "condition recorded for the selected candidate's work (its lead and the leads "
                  "under it, in the rounds its revision descends from) was met, as failed when "
                  "one was not, and not at all when none was recorded.")

_EXTENSIONS = ("py", "js", "ts", "tsx", "jsx", "go", "rs", "java", "rb", "md", "json", "yaml",
               "yml", "toml", "txt", "html", "css", "sh", "cfg", "ini", "csv", "sql", "c", "h")
_PATH = re.compile(r"^[\w.-]+(?:/[\w.-]+)*\.(?:" + "|".join(_EXTENSIONS) + r")$|^[\w.-]+(?:/[\w.-]+)+/?$")
_BACKTICK = re.compile(r"`([^`\n]{1,80})`")
_QUOTED = re.compile(r"(?:^|(?<=[\s(\[]))([\"'])([^\"'\n]{2,80})\1(?=[\s.,;:)\]!?]|$)")
_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
_SUITE = re.compile(
    r"\b(?:(?:the|all|all the|existing|all existing|all of the existing|full|whole|entire|"
    r"project'?s?)\s+(?:test suite|suite|tests|unit tests)|test suite)\s+(?:still\s+)?"
    r"(?:pass|passes|are green|is green|succeeds?)\b", re.IGNORECASE)


# Returns: A criterion's distinctive terms as (kind, spellings): code (a name with "_", ".",
#   "()", camelCase or in backticks), path (a file or folder, also its dotted form, name and
#   stem), quoted text, or a number. Plain words are not terms.
def criterion_terms(text: str) -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()

    # Adds a term once (by its first spelling, case-insensitively), keeping spellings of 2+ characters.
    def add(kind: str, *spellings: str) -> None:
        keep = tuple(dict.fromkeys(x for x in spellings if x and len(x) >= 2))
        if keep and keep[0].lower() not in seen:
            seen.add(keep[0].lower())
            out.append((kind, keep))

    for m in _BACKTICK.finditer(text):
        token = m.group(1).strip()
        if _PATH.match(token):
            p = PurePosixPath(token)
            add("path", token, ".".join(p.with_suffix("").parts), p.name, p.stem)
        else:
            # `Name(args)` is also spelled as the name it calls.
            add("code", token.removesuffix("()"), re.sub(r"\(.*\)$", "", token).strip())
    rest = _BACKTICK.sub(" ", text)
    for m in _QUOTED.finditer(rest):
        add("quoted", m.group(2).strip())
    plain = _QUOTED.sub(" ", rest)
    for m in re.finditer(r"[\w./-]+", plain):
        token = m.group().strip(".-")
        call = plain[m.end():m.end() + 1] == "("
        if not token:
            continue
        if _NUMBER.match(token):
            add("number", token)
        elif _PATH.match(token) and ("/" in token or "." in token):
            p = PurePosixPath(token.rstrip("/"))
            add("path", token.rstrip("/"), ".".join(p.with_suffix("").parts), p.name, p.stem)
        elif call or "_" in token or re.search(r"[a-z][A-Z]", token) or (
                "." in token and all(len(part) >= 2 for part in token.split("."))):
            add("code", token)
    return out


# Returns: True when `spelling` appears in `text` as a whole token, ignoring case.
def _mentions(text: str, spelling: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(spelling) + r"(?![A-Za-z0-9])",
                     text, re.IGNORECASE) is not None


_STOP = frozenset("""a an the it its is are be been being to of in on at by for with and or as
that this these those when then than so must should shall will would can could does do did has
have had was were which who whose what where how also any all each every same such into from
up down out over under after before there here they them their""".split())  # noqa: SIM905


# Returns: The lowercase words of 3+ letters in `text` that are not stop words.
def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 3 and w not in _STOP}


# Links unmarked tests to criteria by LINK_RULE.
# Inputs: texts maps a test id to its text, whose first line is the test's name.
# Returns: {test id: {criterion id: the terms (or words) it shares}}.
def term_links(criteria: Sequence[Criterion], texts: Mapping[str, str]) -> dict[str, dict[str, list[str]]]:
    out: dict[str, dict[str, list[str]]] = {}
    for c in criteria:
        terms = criterion_terms(c.text)
        names = [t for t in terms if t[0] != "number"]
        words = _words(c.text)
        for tid, text in texts.items():
            hit = [(kind, next(x for x in sp if _mentions(text, x))) for kind, sp in terms
                   if any(_mentions(text, x) for x in sp)]
            hit_names = [t for k, t in hit if k != "number"]
            if names and ((hit_names and len(hit) >= 2) or (len(names) == 1 and hit_names)):
                out.setdefault(tid, {})[c.id] = [t for _k, t in hit]
                continue
            # The test's name says the criterion in its own words.
            shared = sorted(words & set(text.split("\n", 1)[0].lower().replace("_", " ").split()))
            if len(shared) >= 3 and len(shared) >= 0.6 * len(words):
                out.setdefault(tid, {})[c.id] = shared
    return out


# "passes pytest -q", "`python -m pytest` passes", "is green under pytest": the
# criterion names the suite's own command.
_SUITE_COMMAND = re.compile(
    r"\b(?:pass(?:es)?|succeeds?|is\s+green\s+under|runs\s+green\s+under)\s+[`'\"]?"
    r"(?:python3?\s+-m\s+)?pytest\b(?:\s+-q)?[`'\"]?|"
    r"[`'\"]?(?:python3?\s+-m\s+)?pytest(?:\s+-q)?[`'\"]?\s+(?:still\s+)?"
    r"(?:passes|pass|succeeds?|is\s+green)\b", re.IGNORECASE)
SUITE_CHECK = "The project's test suite"


# Returns: Why a criterion is the whole test suite passing ("" when it is not): the task
#   states it (kind "suite"), or its words name the suite or its pytest command. Then
#   Haskap's own suite run on the candidate is its evidence, never a test that names it.
def suite_rule(criterion: Criterion, kind: Mapping | None = None) -> str:
    if kind and kind.get("suite"):
        return "the task states it: tests, scope suite"
    m = _SUITE.search(criterion.text) or _SUITE_COMMAND.search(criterion.text)
    return f"it names the test suite: \u201c{m.group(0).strip()}\u201d" if m else ""


# Returns: The ids of the criteria that say the existing tests (the suite) pass.
def suite_criteria(criteria: Sequence[Criterion],
                   kinds: Mapping[str, Mapping] | None = None) -> list[str]:
    return [c.id for c in criteria if suite_rule(c, (kinds or {}).get(c.id))]


# Returns: True for conventionally named Python or JavaScript test files.
def is_test_file(path: str) -> bool:
    name = PurePosixPath(path).name
    return (name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))
            or any(name.endswith(f".{kind}.{ext}") for kind in ("test", "spec")
                   for ext in ("js", "cjs", "mjs")))


# ---------------------------------------------------------------- results

# Returns: A path as a dotted module path without its suffix.
def _dotted(path: str) -> str:
    return ".".join(PurePosixPath(path).with_suffix("").parts)


# Reads each test id's result from a JUnit report.
# Returns: {test id: "passed" | "failed" (a failure or an error in any of its cases) |
#   "skipped" | "not_run" (no case for it, or no report)}. Parametrized cases of one test are
#   one result; without a file attribute only an exact module path matches.
def results_from(report: junit.Report | None, test_ids: Iterable[str]) -> dict[str, str]:
    found: dict[str, list[str]] = {t: [] for t in test_ids}
    if report is not None:
        for case in report.cases:
            base = case.name.split("[", 1)[0]
            for tid, seen in found.items():
                path, _, rest = tid.partition("::")
                cls, _, func = rest.rpartition("::")
                if base != func:
                    continue
                dotted = _dotted(path)
                if case.file:
                    same_file = PurePosixPath(case.file) == PurePosixPath(path)
                    owner = case.classname[len(dotted) + 1:] if case.classname.startswith(
                        dotted + ".") else ("" if case.classname == dotted else
                                            case.classname.rsplit(".", 1)[-1])
                else:
                    # No file attribute: only an exact module path is accepted.
                    same_file = case.classname in (dotted, f"{dotted}.{cls}" if cls else dotted)
                    owner = cls if case.classname == f"{dotted}.{cls}" else ""
                if same_file and owner == cls:
                    seen.append(case.status)
    out = {}
    for tid, statuses in found.items():
        out[tid] = ("not_run" if not statuses else
                    "failed" if any(s in ("failed", "error") for s in statuses) else
                    "passed" if "passed" in statuses else "skipped")
    return out


# ---------------------------------------------------------------- the verdict

# One candidate's completeness verdict: each criterion's row (id, status, basis, evidence,
# notes, ...) as `assess` builds it, whether Haskap ran the tests, the acceptance tests'
# summary and test file collisions, plus what decides the gate's acceptance check.
@dataclass
class Report:
    criteria: list[dict] = field(default_factory=list)
    source: str = "listed"
    # Whether the harness ran the tests that name criteria (a JUnit report
    # was read), and if not, why not.
    tests_ran: bool = False
    note: str = ""
    # Criteria ids a test or review named that the task does not have.
    unknown: list[str] = field(default_factory=list)
    # The test engineer's acceptance tests on this candidate, named or not:
    # ``{"total", "passed", "failed": [ids], "unknown": [ids]}`` ({} when the
    # run has none). A failed or unknown one is a required check not passed.
    acceptance: dict = field(default_factory=dict)
    # A candidate's own test file at an acceptance test file's path, and the
    # name it ran under beside it: ``[{"path", "own_as"}]``.
    collisions: list[dict] = field(default_factory=list)
    # Haskap's own pytest run of these tests (marked_provenance); {} when none ran.
    test_run: dict = field(default_factory=dict)

    # The number of criteria.
    @property
    def total(self) -> int:
        return len(self.criteria)

    # The number of criteria with status "covered".
    @property
    def covered(self) -> int:
        return sum(1 for c in self.criteria if c["status"] == "covered")

    # The ids of every criterion not shown met (any status other than covered and
    # not_applicable).
    @property
    def incomplete(self) -> list[str]:
        return [c["id"] for c in self.criteria if c["status"] not in DONE]

    # True when every criterion is covered or not applicable (nothing is incomplete).
    @property
    def complete(self) -> bool:
        return not self.incomplete

    # The criteria a required check did not pass on this candidate (failing or unverified):
    # such a run never ends ready.
    @property
    def blocking(self) -> list[str]:
        return [c["id"] for c in self.criteria if c["status"] in ("failing", "unverified")]

    # True when a required check did not pass: a blocking criterion, or an acceptance test that
    # names no criterion and failed or has no result.
    @property
    def required_failed(self) -> bool:
        return bool(self.blocking or self.acceptance.get("failed")
                    or self.acceptance.get("unknown"))

    # Returns: The report as a plain dict with the derived counts and lists.
    def record(self) -> dict:
        return {"criteria": self.criteria, "criteria_source": self.source, "covered": self.covered,
                "total": self.total, "incomplete": self.incomplete, "complete": self.complete,
                "tests_ran": self.tests_ran, "note": self.note, "unknown": self.unknown,
                "blocking": self.blocking, "acceptance": self.acceptance,
                "collisions": self.collisions, "test_run": self.test_run}


# ---------------------------------------------------------------- evidence states

# A criterion's evidence state, as the run page and approval show it.
STATES = ("verified_by_check", "supported_by_execution", "reviewer_only", "unverified", "failed",
          "not_applicable")
STATE_LABELS = {"verified_by_check": "Verified by objective check",
                "supported_by_execution": "Supported by recorded execution evidence",
                "reviewer_only": "Reviewer-supported only",
                "unverified": "Unverified", "failed": "Failed", "not_applicable": "Not applicable"}
# A criterion's acceptance class: the one classification the Review and Approve tabs, the
# drafts and the approval words show. verified needs Haskap's own evidence (an objective
# check, a test run, a record); a reviewer's account alone is reviewer_supported.
ACCEPTANCE = ("verified", "reviewer_supported", "unverified", "failed", "not_applicable")
ACCEPTANCE_OF = {"verified_by_check": "verified", "supported_by_execution": "verified",
                 "reviewer_only": "reviewer_supported", "unverified": "unverified",
                 "failed": "failed", "not_applicable": "not_applicable"}
ACCEPTANCE_LABELS = {"verified": "Verified", "reviewer_supported": "Reviewer-supported only",
                     "unverified": "Unverified", "failed": "Failed",
                     "not_applicable": "Not applicable"}


# Returns: The acceptance class of evidence state `state` (STATES); "unverified" for a
#   state it does not know.
def acceptance_class(state: str) -> str:
    return ACCEPTANCE_OF.get(str(state or ""), "unverified")


# Returns: The words every page says for the criteria approval accepts as not independently
#   verified (needs, in order): {"headline": "3 criteria need verification", "line": "AC1,
#   AC2, AC3 are not independently verified.", "acknowledgment": "I understand that 3
#   criteria have not been independently verified."}; singular for one; "", "" and None for
#   none.
def needs_words(needs: Sequence[str]) -> dict:
    n = len(needs)
    if not n:
        return {"headline": "", "line": "", "acknowledgment": None}
    return {"headline": f"{n} criteri{'on needs' if n == 1 else 'a need'} verification",
            "line": f"{', '.join(needs)} {'is' if n == 1 else 'are'} not independently verified.",
            "acknowledgment": (f"I understand that {n} criteri"
                               + ("on has" if n == 1 else "a have")
                               + " not been independently verified.")}


_BASIS_WORDS = {"test": "a test linked to it passed in Haskap's run on the candidate",
                "check": "a check Haskap measured on the candidate passed",
                "execution": "the run's records show it",
                "objective": "Haskap's objective check passed"}


# The suite run's detail as evaluate_run() writes it: the command Haskap ran, then the rule
# that linked the criterion.
_SUITE_DETAIL = re.compile(r"run on the change by the harness: (?P<cmd>[^;]+);.*"
                           r"\(linked because (?P<why>.+)\)\s*$")


# Returns: What links a criterion covered on a test basis to the passing evidence, said
#   exactly: a test that names it (covers:) or shares terms with it, by name; else the
#   suite run, with what the criterion names (or that the task states it) and the command
#   Haskap ran, which exited 0. "" when evidence holds neither.
def _test_link_words(evidence: Sequence[Mapping]) -> str:
    test = next((e for e in evidence if e.get("kind") == "test" and e.get("result") == "passed"
                 and not e.get("static")), None)
    if test is not None:
        how = ("a test that names it (covers:)" if test.get("link") == "marker" else
               "a test that shares " + ", ".join(str(t) for t in test.get("terms") or [])
               + " with it")
        return f"{how}, {test.get('test')}, passed in Haskap's run on the candidate"
    suite = next((e for e in evidence if e.get("kind") == "check" and e.get("name") == SUITE_CHECK
                  and e.get("result") == "passed"), None)
    if suite is None:
        return ""
    m = _SUITE_DETAIL.search(str(suite.get("detail") or ""))
    if m is None:
        return "Haskap's run of the project's test suite on the candidate passed"
    why, named = m.group("why").strip(), "it names the test suite: "
    if why.startswith("the task states it"):
        linked = "the task states it is the test suite"
    elif why.startswith(named):
        linked = f"it names the test suite ({why[len(named):]})"
    else:
        linked = why
    return (f"{linked}, and the suite command Haskap ran on the candidate "
            f"(`{m.group('cmd').strip()}`) exited 0 in the run's checks")


# Returns: What one evidence entry is, in a few words, for a reason.
def _what(e: Mapping) -> str:
    if e.get("kind") == "test":
        return f"test {e.get('test')}"
    return str(e.get("name") or e.get("kind") or "evidence")


# Gives a criterion row its evidence state and a one-sentence reason.
# Inputs: status, basis and evidence as assess (or a recorded completeness row) has them.
# Returns: (state, reason). failed for a failing status (a test, check, record or objective
#   check refuted it); unverified for an acceptance test with no result, for nothing that
#   shows it, and for not yet due; not_applicable; for covered, verified_by_check when an
#   objective check passed, else supported_by_execution (a covered row whose basis is a
#   review is reviewer_only); reviewer_only for review_only.
def evidence_state(status: str, basis: str, evidence: Sequence[Mapping]) -> tuple[str, str]:
    counted = [e for e in evidence or () if isinstance(e, Mapping) and not e.get("not_counted")]
    objective = [e for e in counted if e.get("kind") == "objective"]
    if status == "not_applicable":
        why = next((str(e.get("detail")) for e in objective if e.get("result") == "not_applicable"), "")
        return "not_applicable", f"Its condition does not hold on this candidate: {why}" if why \
            else "Its condition does not hold on this candidate"
    disputed = next((e for e in objective if e.get("result") == "disputed"), None)
    handed = next((e for e in objective if e.get("result") == "to_reviewer"), None)
    if status == "failing" and disputed is not None and not any(
            e.get("result") == "failed" for e in counted):
        return "failed", (f"{str(disputed.get('detail') or '')[:400]}; the CAD Reviewer did not "
                          "state it met in its 3D review of this candidate")
    if status == "failing":
        bad = next((e for e in counted if e.get("result") == "failed"), None)
        if bad is None:
            return "failed", "A check of it failed on this candidate"
        detail = str(bad.get("detail") or "")
        return "failed", f"{_what(bad)} failed" + (f": {detail[:240]}" if detail else "")
    if status == "unverified":
        return "unverified", ("Its acceptance test did not run to a result on this candidate, so "
                              "it is not shown either way")
    if status == "covered" and basis not in ("review", "cad_review", "dispute"):
        passed = [e for e in objective if e.get("result") == "passed"]
        if passed:
            return "verified_by_check", str(passed[-1].get("detail") or "Haskap's objective check passed")
        open_check = any(e.get("result") == "no_result" for e in objective)
        words = (_test_link_words(counted) if basis == "test" else "") \
            or _BASIS_WORDS.get(basis, "recorded evidence shows it")
        # Only the first letter is raised: str.capitalize() would lower "Haskap's" too.
        return "supported_by_execution", words[:1].upper() + words[1:] + (
            "; Haskap's objective check of its words could not show it" if open_check
            else "; its words state nothing Haskap checks objectively")
    if status == "covered" and basis == "cad_review":
        why = (f"{str(disputed.get('detail') or '')[:400]}. " if disputed is not None else
               f"Haskap's CAD check handed it to the CAD Reviewer: "
               f"{str(handed.get('detail') or '')[:300]}. " if handed is not None else "")
        return "reviewer_only", (why + "Judged by the CAD Reviewer in its 3D review of this "
                                 "candidate: reviewer-judged, not measured by Haskap")
    if status == "covered" and basis == "dispute":
        return "reviewer_only", (f"{str((disputed or {}).get('detail') or '')[:400]}. No CAD "
                                 "review decides it: you decide on Approve")
    if status == "review_only" and basis == "person":
        return "reviewer_only", PERSON_JUDGES
    if status in ("review_only", "covered"):
        return "reviewer_only", ("Only a reviewer's account supports it; no objective check, test "
                                 "or record shows it")
    if status == "not_yet_due":
        return "unverified", "Not yet due: a later milestone or the final verification checks it"
    open_check = next((e for e in objective if e.get("result") in ("no_result", "to_reviewer")),
                      None)
    if open_check is not None and open_check.get("result") == "to_reviewer":
        return "unverified", ("Haskap's CAD check handed it to the CAD Reviewer, and no CAD "
                              "review of this candidate stated it met: "
                              + str(open_check.get("detail") or "")[:240])
    if open_check is not None:
        return "unverified", ("Haskap's objective check could not show it: "
                              + str(open_check.get("detail") or "")[:240])
    return "unverified", "No passing test, check or record shows it"


# Returns: {"state", "reason"} for a row (evidence_state).
def _state_fields(status: str, basis: str, evidence: Sequence[Mapping]) -> dict:
    state, reason = evidence_state(status, basis, evidence)
    return {"state": state, "reason": reason}


# Computes each criterion's status and evidence from the given inputs only.
# Inputs: markers (test id -> criteria it names), origins (test id -> "acceptance" or
#   "candidate"), results (test id -> result), checks ({name, criteria, passed, detail}),
#   reviews ({role, criteria}, from passes that are reviews), untestable (the test engineer's
#   {item, reason}), links (term links for unmarked tests), static (tests that only inspect
#   files or names, or can skip themselves: their pass is no evidence, their failure still
#   is), execution ({name, criteria, passed (None when nothing was recorded), detail, facts}),
#   corrected (test id -> the test engineer's recorded correction), acceptance_ids (every
#   acceptance test id; default: the "acceptance" ones in origins), kinds (criterion id ->
#   recorded evidence kind; default behaviour), objective (criterion id -> its objective
#   check's evidence entry, criterion_checks.evidence_entry; behaviour criteria only).
# Returns: A Report. For a behaviour criterion: any failed evidence makes it failing;
#   otherwise an acceptance test naming it without a result makes it unverified; otherwise
#   an objective check that found its condition false makes it not_applicable; otherwise a
#   passing non-static test (or SUITE_CHECK), check, execution record or objective check
#   covers it; else review_only or uncovered. For another kind, evidence that is not one of
#   its parts is marked not_counted, and it is covered only with an evidence path and every
#   part shown. Every row gets "state" and "reason" (evidence_state).
def assess(criteria: Sequence[Criterion], *, source: str = "listed",
           markers: Mapping[str, set[str]] | None = None,
           origins: Mapping[str, str] | None = None,
           results: Mapping[str, str] | None = None,
           checks: Sequence[Mapping] = (),
           reviews: Sequence[Mapping] = (),
           untestable: Sequence[Mapping] = (),
           links: Mapping[str, Mapping[str, list[str]]] | None = None,
           tests_ran: bool = False, note: str = "",
           static: Iterable[str] = (),
           execution: Sequence[Mapping] = (),
           corrected: Mapping[str, Mapping] | None = None,
           acceptance_ids: Iterable[str] | None = None,
           kinds: Mapping[str, Mapping] | None = None,
           objective: Mapping[str, Mapping] | None = None) -> Report:
    static = set(static)
    corrected = corrected or {}
    kinds = kinds or {}
    objective = objective or {}
    known = {c.id for c in criteria}
    links = links or {}
    markers, origins, results = markers or {}, origins or {}, results or {}
    unknown: set[str] = set()
    out = []
    for c in criteria:
        evidence: list[dict] = []
        for tid in sorted(t for t, ids in markers.items() if c.id in ids):
            evidence.append({"kind": "test", "test": tid, "link": "marker",
                             "origin": origins.get(tid, "candidate"),
                             "result": results.get(tid, "not_run")})
        for tid in sorted(t for t, by in links.items() if c.id in by and not markers.get(t)):
            evidence.append({"kind": "test", "test": tid, "link": "terms",
                             "terms": list(links[tid][c.id])[:8],
                             "origin": origins.get(tid, "candidate"),
                             "result": results.get(tid, "not_run")})
        for ch in checks:
            if c.id in set(ch.get("criteria") or ()):
                evidence.append({"kind": "check", "name": str(ch.get("name") or "check"),
                                 "result": "passed" if ch.get("passed") else "failed",
                                 "detail": str(ch.get("detail") or "")[:300],
                                 # Who verified it, when the check says (a rubric:
                                 # Haskap's mechanical checks and the Evaluator).
                                 **({"verified_by": str(ch["verified_by"])}
                                    if ch.get("verified_by") else {})})
        for ex in execution:
            if c.id in set(ex.get("criteria") or ()):
                ok = ex.get("passed")
                evidence.append({"kind": "execution", "name": str(ex.get("name") or "records"),
                                 "aspect": str(ex.get("aspect") or ""),
                                 "result": "not_run" if ok is None else
                                 "passed" if ok else "failed",
                                 "detail": str(ex.get("detail") or "")[:300],
                                 "facts": [str(f)[:300] for f in ex.get("facts") or []][:12]})
        kind_of = (kinds.get(c.id) or {}).get("kind", "behaviour")
        if c.id in objective and kind_of == "behaviour":
            evidence.append(dict(objective[c.id]))
        for rv in reviews:
            if c.id in set(rv.get("criteria") or ()):
                evidence.append({"kind": "review", "role": str(rv.get("role") or ""),
                                 "result": "verified"})
        from harness.decide.test_first import untestable_refusal

        for e in evidence:
            if e["kind"] == "test" and e["test"] in static:
                e["static"] = True
            if e["kind"] == "test" and e["test"] in corrected:
                e["corrected"] = dict(corrected[e["test"]])
        notes = [(f"Listed as untestable, not accepted: {untestable_refusal(u)}"
                  if untestable_refusal(u) else f"Could not be tested automatically: {u.get('reason')}")
                 for u in untestable
                 if c.id in {f"AC{int(n)}" for n in _ID.findall(str(u.get("item") or ""))}
                 and u.get("reason")]
        kind = dict(kinds.get(c.id) or {"kind": "behaviour", "aspects": [], "evidence_path": True})
        if kind["kind"] != "behaviour":
            # How the work was done, or a protected input Haskap guards: shown
            # by the run's records only. A test or a model-mapped check that
            # names it is kept, marked, and counts neither way.
            parts = set(kind["aspects"])
            for e in evidence:
                if (e["kind"] == "test" and "tests" not in parts) or (
                        e["kind"] == "check" and e["name"] != "The project's test suite"
                        and not parts & {"tests", "measure"}):
                    e["not_counted"] = {
                        "process": "a repository test or a page check does not show how the "
                                   "work was done",
                        "protected": "Haskap guards a protected input itself; a test shows "
                                     "nothing about it",
                        "measure": "it is shown by the evaluator's measurement, not a test",
                        "review_only": "only a person's judgement shows it"}.get(
                            kind["kind"], "not the evidence the task states for it")
        counted = [e for e in evidence if not e.get("not_counted")]
        if kind["kind"] != "behaviour":
            need = kind["aspects"] or [{"protected": "protected", "measure": "measure"}.get(
                kind["kind"], kind["kind"])]
            shown = {e.get("aspect") for e in counted
                     if e["kind"] == "execution" and e["result"] == "passed"}
            # A part shown by tests or a measurement, beside the records: every
            # part is required, and one shown alone never covers the criterion.
            unknown_tests = [e for e in counted if e["kind"] == "test"
                             and e["origin"] == "acceptance"
                             and e["result"] in ("not_run", "skipped", "suspect_test")]
            if "tests" in need and not unknown_tests and any(
                    e["kind"] in ("test", "check") and e["result"] == "passed"
                    and not e.get("static") for e in counted):
                shown.add("tests")
            if "measure" in need and any(e["kind"] == "check" and e["result"] == "passed"
                                         for e in counted):
                shown.add("measure")
            failed = [e for e in counted if e["result"] == "failed"]
            if failed:
                status, basis = "failing", next(k for k in ("execution", "test", "check")
                                                if any(e["kind"] == k for e in failed))
            elif "tests" in need and unknown_tests:
                status, basis = "unverified", "test"
            elif kind["evidence_path"] and set(need) <= shown:
                # The CAD Reviewer's statement is reviewer-judged evidence: covered, never
                # said verified (evidence_state: reviewer_only).
                status, basis = "covered", ("cad_review" if need == ["cad_review"] else
                                            "execution" if need != ["measure"] else "check")
            elif any(e["kind"] == "review" for e in evidence):
                status, basis = "review_only", "review"
            elif kind["kind"] == "review_only":
                # Stated as only a person's judgement: the person judges it on Approve (never
                # met by Haskap; the loop does not wait for it, harness.loop.engine).
                status, basis = "review_only", "person"
            else:
                status, basis = "uncovered", ""
            if kind["kind"] == "review_only":
                notes.append("Only a person's or a reviewer's judgement shows it: never counted as "
                             "met by Haskap")
            elif kind["kind"] == "measure" and status == "uncovered":
                notes.append("Shown by the evaluator's measurement of the candidate"
                             + (f" ({kind.get('metric')})" if kind.get("metric") else "")
                             + ", which this report does not hold")
            elif not kind["evidence_path"]:
                notes.append("Haskap has no record that can show "
                             + (", ".join(a for a in need if a not in RULED_ASPECTS)
                                or "it (it names no protected input)")
                             + ": no evidence path (Haskap's gap, not the builders' to repair)")
            elif status == "uncovered":
                notes.append(("Not every part is shown: " if len(need) > 1 else
                              "The run's records do not show it: ")
                             + ", ".join(sorted(set(need) - shown)) + " not shown"
                             + (" (" + ", ".join(sorted(set(need) & shown)) + " shown)"
                                if set(need) & shown else ""))
            out.append({"id": c.id, "text": c.text, "status": status, "basis": basis,
                        **_state_fields(status, basis, evidence),
                        "verified_by": (_credited(basis, evidence) if status == "covered" else ""),
                        "kind": kind["kind"], "aspects": list(kind["aspects"]),
                        "classified_by": kind.get("said") or kind.get("classified_by", ""),
                        "verify_by": kind.get("verify_by", ""),
                        "verify_source": kind.get("source", ""),
                        "evidence_path": bool(kind["evidence_path"]),
                        # The parts not shown on this candidate.
                        "unshown": sorted(set(need) - shown) if status != "covered" else [],
                        "evidence": evidence, "notes": notes})
            continue
        if kind.get("cad_check") and not kind.get("tests_count", True):
            # Stated as shown by Haskap's CAD check alone: a test, a page check or a record
            # naming it is kept and counts neither way (the CAD Reviewer's 3D statement is the
            # check's own hand-off).
            for e in evidence:
                if e["kind"] in ("test", "check") or (e["kind"] == "execution"
                                                      and e.get("aspect") != "cad_review"):
                    e["not_counted"] = "it is shown by Haskap's CAD check, not by a test"
        use = [e for e in evidence if not e.get("not_counted")]
        failed = [e for e in use if e["result"] == "failed"]
        # A required (acceptance) test with no result on this candidate: not
        # a pass, whatever else supports the criterion.
        no_result = [e for e in use if e["kind"] == "test" and e["origin"] == "acceptance"
                     and e["result"] in ("not_run", "skipped", "suspect_test")]
        # Haskap's own suite run, for a criterion that is the whole suite
        # (suite_rule), is test evidence: verified by haskap:tests.
        passed_tests = [e for e in use if (e["kind"] == "test" and e["result"] == "passed"
                                           and not e.get("static"))
                        or (e["kind"] == "check" and e["name"] == SUITE_CHECK
                            and e["result"] == "passed")]
        passed_checks = [e for e in use if e["kind"] == "check" and e["result"] == "passed"]
        passed_runs = [e for e in use if e["kind"] == "execution" and e["result"] == "passed"]
        cad_entry = next((e for e in use if e["kind"] == "objective"), {})
        objective_result = cad_entry.get("result", "")
        # The CAD Reviewer's 3D statement of this candidate, for a criterion the CAD check
        # handed to it or the builder disputes.
        judged = any(e["kind"] == "execution" and e.get("aspect") == "cad_review"
                     and e["result"] == "passed" for e in use)
        reviewed = [e for e in use if e["kind"] == "review"]
        if failed:
            status, basis = "failing", next(k for k in ("test", "check", "execution", "objective")
                                            if any(e["kind"] == k for e in failed))
        elif no_result:
            status, basis = "unverified", "test"
        elif objective_result == "not_applicable":
            status, basis = "not_applicable", "objective"
        elif objective_result in ("to_reviewer", "disputed"):
            status, basis = (("covered", "cad_review") if judged else
                             ("covered", "dispute") if objective_result == "disputed"
                             and cad_entry.get("decides") == "person" else
                             ("failing", "objective") if objective_result == "disputed" else
                             ("uncovered", ""))
        elif passed_tests:
            status, basis = "covered", "test"
        elif passed_checks:
            status, basis = "covered", "check"
        elif passed_runs:
            status, basis = "covered", "execution"
        elif objective_result == "passed":
            status, basis = "covered", "objective"
        elif reviewed:
            # The reviewer's account, labelled so: never "met" on its own.
            status, basis = "review_only", "review"
        else:
            status, basis = "uncovered", ""
        if status == "unverified":
            notes.append("Its acceptance test did not run to a result on this candidate: a "
                         "required check whose result is unknown, so it is not shown met")
        if status == "uncovered" and any(e["result"] in ("not_run", "skipped") for e in evidence):
            notes.append("A test names it, but it did not run to a result")
        if any(e["result"] == "suspect_test" for e in evidence):
            notes.append("Its acceptance test is suspected to be defective (it raised in its own code "
                         "the same way on the base and on every candidate): it shows nothing either "
                         "way until the test engineer corrects it and it runs again")
        if status == "uncovered" and any(e.get("static") and e["result"] == "passed" for e in evidence):
            notes.append("Only tests that check that files or names exist, or that can skip "
                         "themselves, name it: they do not show its behaviour")
        if any(e["kind"] == "execution" and e["result"] == "not_run" for e in evidence) \
                and status == "uncovered":
            notes.append("The approved plan requires delegation, but no delegation condition "
                         "was recorded for this candidate's work")
        out.append({"id": c.id, "text": c.text, "status": status, "basis": basis,
                    **_state_fields(status, basis, evidence),
                    "verified_by": _credited(basis, evidence) if status == "covered" else "",
                    "kind": "behaviour", "aspects": [], "classified_by": kind.get("classified_by", ""),
                    "verify_by": kind.get("verify_by", "tests"),
                    "verify_source": kind.get("source", ""),
                    "evidence_path": True, "evidence": evidence, "notes": notes})
    for ids in markers.values():
        unknown |= set(ids) - known
    for group in (*checks, *reviews):
        unknown |= set(group.get("criteria") or ()) - known
    # Every acceptance test, named or not: each is a required check.
    ids = sorted(set(acceptance_ids) if acceptance_ids is not None else
                 {t for t, o in origins.items() if o == "acceptance"})
    acceptance = ({"total": len(ids),
                   "passed": sum(1 for t in ids if results.get(t) == "passed"),
                   "failed": [t for t in ids if results.get(t) == "failed"],
                   "unknown": [t for t in ids if results.get(t, "not_run") in
                               ("not_run", "skipped", "suspect_test")]} if ids else {})
    return Report(criteria=out, source=source, tests_ran=tests_ran, note=note,
                  unknown=sorted(unknown, key=lambda x: int(x[2:]) if x[2:].isdigit() else 0),
                  acceptance=acceptance)


# Returns: The criterion ids written in a reviewer's list ("AC2", "ac 3: ..."), in order, once each.
def criteria_named(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    for v in values or ():
        for n in _ID.findall(str(v)):
            if f"AC{int(n)}" not in out:
                out.append(f"AC{int(n)}")
    return out


# Returns: Text without surrounding quotes and a final full stop, case-folded, spaces collapsed.
def _plain(text: str) -> str:
    quoted = str(text or "").strip().strip("\"'\u201c\u201d\u2018\u2019")
    return " ".join(quoted.rstrip(".").casefold().split())


# Returns: [id] of the criterion `text` quotes word for word (case, spacing, surrounding
#   quotes and a final full stop aside), or []; a paraphrase names nothing.
def quoted_criterion(criteria: Sequence[Criterion], text: str) -> list[str]:
    want = _plain(text)
    return [c.id for c in criteria if want and _plain(c.text) == want][:1]


# ---------------------------------------------------------------- running the tests

# Returns: the pytest or mixed-runner argv, writing JUnit into `report`.
def marked_argv(python: str, copy: str, report: str, files: Sequence[str]) -> list[str]:
    if any(PurePosixPath(rel).suffix != ".py" for rel in files):
        return [python, str(Path(__file__).with_name("marked_runner.py")),
                python, copy, report, *files]
    return [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", copy,
            "-o", "junit_family=xunit1", f"--junitxml={report}/junit.xml", *files]


# Returns: the provenance record of a run_marked_tests run (harness.record.check_provenance):
#   ran as it filled it, the JUnit report's counts, kept_at the report's path relative to the
#   run directory; state skipped when nothing ran, interrupted when no report came back,
#   failed when a test failed or errored, else passed. {} when nothing was started.
def marked_provenance(ran: Mapping, report, *, check: str, candidate: Mapping,
                      kept_at: str = "") -> dict:
    from harness.record import check_provenance

    if not ran.get("argv"):
        return {}
    counts = check_provenance.counts_from_junit(report)
    state = ("interrupted" if report is None else
             "failed" if counts.get("failed") or counts.get("errors")
             or ran.get("exit_code") not in (None, 0) else
             "skipped" if not report.cases or counts.get("skipped") else "passed")
    return check_provenance.build(
        check=check, state=state, started_at=str(ran.get("started_at") or ""),
        ended_at=str(ran.get("ended_at") or ""), command=list(ran["argv"]),
        cwd="<copy>", candidate=candidate, exit_code=ran.get("exit_code"), counts=counts,
        counts_from="junit", evidence_path=kept_at if report is not None else "")


# Runs Python with pytest and JavaScript with Node on a confined candidate copy.
# JavaScript results are required file-level checks, not guessed individual test ids.
# Inputs: tree is the candidate's committed tree; overlay maps paths to text written into the
#   copy (the acceptance tests, and renamed colliding candidate files); files are the test
#   files to run; keep receives the report; timeout is in seconds; python is the
#   interpreter pytest runs with (default: the first on the confined process's PATH, the
#   run's own environment inside a run).
# Returns: (report, note): the report is None with the note saying why when there is nothing
#   to run, the tree is missing, the run raised (any exception) or no readable report was
#   written. Failing tests are results, not an error.
# Side effects: Copies the tree (without .git and bytecode) into a temporary directory and
#   runs tests there as an untrusted process (harness.runtime.untrusted, kind TESTS) with
#   only the copy and the report folder writable (reads are not confined beyond what the
#   calling process may read); copies the report to keep/junit.xml. With ran, fills it with
#   what was executed: {"argv" (marked_argv's, the temporary folders named <copy> and
#   <report>), "exit_code" (None when it did not end on one), "started_at", "ended_at"}.
def run_marked_tests(tree: Path, *, overlay: Mapping[str, str], files: Sequence[str],
                     keep: Path, timeout: int = 900, python: str = "python",
                     ran: dict | None = None) -> tuple[junit.Report | None, str]:
    from harness.runtime import untrusted

    if not files:
        return None, "no test names an acceptance criterion or shares its terms"
    if not Path(tree).is_dir():
        return None, "the candidate's files were not available to run its tests"
    from harness.runtime import protected_fs

    with protected_fs.temporary_tree("haskap-completeness-") as tmp:
        copy, out = tmp / "tree", tmp / "report"
        out.mkdir()
        # Not the bytecode an earlier test run left in ``tree`` (the candidate's
        # suite runs there first): pytest would load it and report each test as
        # a file of ``tree``, which no criterion's test id would then match.
        shutil.copytree(tree, copy, symlinks=True, ignore=shutil.ignore_patterns(
            ".git", "__pycache__", "*.pyc", "*.pyo"))
        for rel, text in overlay.items():
            dest = copy / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
        from harness.record import check_provenance

        argv = marked_argv(python, str(copy), str(out), files)
        if ran is not None:
            ran.update(argv=marked_argv(python, "<copy>", "<report>", files), exit_code=None,
                       started_at=check_provenance.now())
        try:
            proc = untrusted.run(argv, kind=untrusted.TESTS, cwd=copy, writable=[out],
                                 timeout=timeout)
            if ran is not None:
                ran["exit_code"] = proc.returncode
        except Exception as exc:  # noqa: BLE001 - tests that cannot run cover nothing
            return None, f"the tests could not be run: {type(exc).__name__}"
        finally:
            if ran is not None:
                ran["ended_at"] = check_provenance.now()
        try:
            report = junit.parse_report(out / "junit.xml")
        except junit.MalformedReport:
            return None, "the test run wrote no readable report"
        keep.mkdir(parents=True, exist_ok=True)
        for artifact in out.iterdir():
            if artifact.is_file() and not artifact.is_symlink():
                shutil.copyfile(artifact, keep / artifact.name)
        return report, ""


# Returns: The candidate's own test files that its change adds or edits, as text from its
#   committed tree (harness.runtime.git_ops.candidate_tree); symlinks and unreadable files skipped.
def _changed_test_sources(build) -> dict[str, str]:
    from harness.runtime.git_ops import candidate_tree

    where = getattr(build, "worktree_path", "") or ""
    root = candidate_tree(where) if where else Path("")
    out: dict[str, str] = {}
    diff = getattr(build, "gate_diff", None) or getattr(build, "diff", None)
    for rel in getattr(diff, "files", ()) or ():
        if not is_test_file(rel):
            continue
        p = root / rel
        try:
            if p.is_file() and not p.is_symlink():
                out[rel] = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return out


# The criteria due at the verification being made (a milestone loop's focus,
# harness.loop.due), or None when every criterion is (a build's final checks, a
# loop's final verification). Set around a loop's judge call (due_only).
_DUE: contextvars.ContextVar[frozenset[str] | None] = contextvars.ContextVar(
    "completeness_due", default=None)


# Within it, evaluate_run runs objective checks only for the criteria in ids (None: all):
# a criterion a later milestone builds is never checked, so never refuted, before it is due.
# Side effects: Sets the _DUE context variable (copied into asyncio.to_thread); restored on exit.
@contextlib.contextmanager
def due_only(ids):
    token = _DUE.set(None if ids is None else frozenset(str(i) for i in ids))
    try:
        yield
    finally:
        _DUE.reset(token)


# Returns: Every test id in the test engineer's acceptance test files, sorted.
def acceptance_test_ids(files: Mapping[str, str]) -> list[str]:
    return sorted(tid for rel, text in files.items() for tid in parse_tests(rel, text))


# Computes the completeness of the selected candidate from what this run holds: the
#   acceptance tests and the candidate's own test files (markers and term links, all run on
#   the candidate; every acceptance test runs, named or not), Haskap's suite run, the
#   browser checks' measured assertions, the run's execution records, the objective checks
#   of criteria whose words state a checkable fact (criterion_checks; a test file one names
#   runs with the others; within due_only, only for the criteria due now) and the reviewers'
#   passes that are reviews.
# Inputs: attempt names a second run on the same candidate (after a recorded test
#   correction), whose report is kept beside the first.
# Returns: The Report, with test file collisions recorded (a candidate file at an acceptance
#   file's path runs beside it under own_name).
# Side effects: Runs the tests (run_marked_tests) on the candidate's committed tree and keeps
#   the JUnit report under run_dir/completeness/<candidate>-r<round>[-<attempt>]/; reads the
#   run's records through harness.decide.execution_evidence.
def evaluate_run(*, ticket, build, outcome, specialists, run_dir: Path,
                 round_no: int, attempt: str = "") -> Report:
    from harness.decide.gate import incomplete_passes

    criteria, source = criteria_of(ticket)
    tests = getattr(specialists, "tests", None) if specialists is not None else None
    acceptance = dict(tests.files) if tests is not None and not tests.rejected else {}
    # A candidate's own test file at the path of an acceptance test file must
    # not be silently replaced by the overlay. Both run: the acceptance file
    # at its own path (its tests keep their recorded ids), the candidate's
    # beside it under its own name (:func:`own_name`), and the collision is
    # recorded.
    own = _changed_test_sources(build)
    tree = Path(getattr(build, "worktree_path", "") or "/nonexistent")
    collisions = [{"path": rel, "own_as": own_name(rel, {*own, *acceptance}, tree)}
                  for rel in sorted(set(own) & set(acceptance))]
    moved = {c["own_as"]: c["path"] for c in collisions}
    own = {next((c["own_as"] for c in collisions if c["path"] == rel), rel): text
           for rel, text in own.items()}
    sources = {**own, **acceptance}
    markers: dict[str, set[str]] = {}
    origins: dict[str, str] = {}
    unmarked: dict[str, str] = {}
    for rel, text in sources.items():
        for tid, (ids, body) in parse_tests(rel, text).items():
            origins[tid] = "acceptance" if rel in acceptance else "candidate"
            if ids:
                markers[tid] = ids
            else:
                unmarked[tid] = body
    links = term_links(criteria, unmarked)
    from harness.decide import criteria_plan, criterion_checks
    from harness.runtime.git_ops import candidate_tree

    kinds = criteria_plan.resolve(ticket)
    # Criteria whose words state a checkable fact (criterion_checks.claims_of); a
    # test file one of them names runs with the others, so its results are read.
    committed = candidate_tree(getattr(build, "worktree_path", "") or "/nonexistent")
    pairs = [(c.id, c.text) for c in criteria]
    # Not a criterion that is not yet due (due_only): a later milestone builds it.
    due = _DUE.get()
    claims = {c.id: found for c in criteria
              if (due is None or c.id in due)
              and (kinds.get(c.id) or {}).get("kind", "behaviour") == "behaviour"
              and (found := criterion_checks.claims_of(c.text, pairs, c.id))}
    named_files = {rel: text for rel in sorted({f for cl in claims.values()
                                          for f in criterion_checks.test_files(cl)})
             if rel not in sources and (text := criterion_checks.read(committed, rel)) is not None}
    # Every acceptance test file, named or not: each acceptance test is a
    # required check, so its result on this candidate is read too.
    files = sorted({tid.split("::", 1)[0] for tid in (*markers, *links)}
                   | set(acceptance)
                   | {rel for cl in claims.values() for rel in criterion_checks.test_files(cl)
                      if rel in sources or rel in named_files})
    keep = Path(run_dir) / "completeness" / (
        f"{getattr(build, 'candidate_id', '') or 'candidate'}-r{round_no}"
        + (f"-{attempt}" if attempt else ""))
    # The committed revision, not the builder's worktree.
    ran: dict = {}
    report, note = run_marked_tests(committed,
                                    overlay={**{c["own_as"]: own[c["own_as"]] for c in collisions},
                                             **acceptance},
                                    files=files, keep=keep, ran=ran)
    test_run = marked_provenance(
        ran, report, check="completeness",
        candidate={"id": getattr(build, "candidate_id", ""),
                   "commit": getattr(build, "commit_sha", "") or ""},
        kept_at=str(keep.relative_to(run_dir)) + "/junit.xml" if keep.is_relative_to(run_dir)
        else "")
    required = acceptance_test_ids(acceptance)
    looked = {rel: text for rel, text in {**sources, **named_files}.items()
              if rel in files}
    results = results_from(report, list(dict.fromkeys(
        [*markers, *links, *required,
         *(tid for rel, text in looked.items() for tid in parse_tests(rel, text))])))
    # An acceptance test suspected to be defective (it raised in its own code,
    # the same way on the base and every candidate: specialists.test_defects)
    # says nothing of this candidate: neither a failure nor a pass.
    suspected = ((getattr(specialists, "suspects", None) or {}).get(getattr(build, "candidate_id", ""))
                 if specialists is not None else None) or {}
    for tid in suspected:
        if results.get(tid) == "failed" and origins.get(tid) == "acceptance":
            results[tid] = "suspect_test"

    checks = []
    tr = getattr(build, "test_results", None)
    for c in criteria:
        why = suite_rule(c, kinds.get(c.id))
        if not why or tr is None:
            continue
        # Haskap's own run of the suite on this candidate: a suite that
        # collected nothing is no pass, a failed one fails the criterion.
        ran = bool(tr.passed and not tr.collected_nothing)
        command = str(getattr(tr, "command", "") or "")
        checks.append({"name": SUITE_CHECK, "criteria": [c.id], "passed": ran,
                       "detail": ("run on the change by the harness"
                                  + (f": {command}" if command else "")
                                  + ("; it collected no tests" if tr.collected_nothing else
                                     "; passed" if ran else "; failed")
                                  + f" (linked because {why})")})
    for r in (getattr(specialists, "results", {}) or {}).get(
            getattr(build, "candidate_id", ""), []) if specialists is not None else []:
        # Held in the model's session and not in Haskap's replay of its steps
        # (harness.specialists.replay_agreement): at the session's recorded
        # pace a failure, else no evidence either way; a withdrawn assertion
        # counts for nothing.
        from harness.specialists import replay_agreement

        split = {a.get("id"): bool(a["replay"].get("paced"))
                 for a in replay_agreement.disagreements(r.assertions or [])}
        measured = {a.get("id"): bool(a.get("passed")) and not split.get(a.get("id"))
                    for a in (r.assertions or []) if isinstance(a, dict)
                    and not a.get("withdrawn") and split.get(a.get("id"), True)}
        # An assertion that passed without showing what it was for (a field's
        # HTML attribute checked where typed text was meant, marked
        # ``not_evidence`` by harness.specialists.browser_worker) is no
        # evidence; a failed one still counts as a failure.
        hollow = {a.get("id") for a in (r.assertions or [])
                  if isinstance(a, dict) and a.get("not_evidence")}
        for chk in ((r.answer or {}).get("checks") or []):
            if not isinstance(chk, dict) or chk.get("outcome") != "checked":
                continue
            named = [a for a in chk.get("assertions") or [] if a in measured]
            ids = (criteria_named([str(chk.get("criterion") or "")])
                   or quoted_criterion(criteria, str(chk.get("criterion") or "")))
            counted = [a for a in named if a not in hollow or not measured[a]]
            if counted and ids:
                left = len(named) - len(counted)
                checks.append({"name": r.label, "criteria": ids,
                               "passed": all(measured[a] for a in counted),
                               "detail": f"{len(counted)} recorded assertion(s)"
                                         + (f"; {left} more not counted: they checked a field's "
                                            "HTML attribute, not what it holds" if left else "")})

    not_reviews = {id(v) for v in incomplete_passes(outcome.verdicts)} if outcome else set()
    reviews = [{"role": v.role.value, "criteria": criteria_named(getattr(v, "criteria_verified", ()))}
               for v in (outcome.verdicts if outcome else ())
               if v.verdict.value == "pass" and id(v) not in not_reviews]
    untestable = list(getattr(tests, "untestable", []) or []) if tests is not None else []
    from harness.decide.test_first import test_kinds

    static = [t for t, k in test_kinds(sources).items() if k["kind"] == "static" or k["skips"]]
    from harness.decide import execution_evidence

    # What shows each criterion met, recorded with it (``kinds``, above): as
    # the task states it (verify_by), or, for a criterion the task states no
    # check for, by fixed words (criterion_kind, recorded as inferred).
    protected = tuple(getattr(ticket, "protected_files", ()) or ())
    execution = execution_evidence.evaluate(criteria, run_dir=Path(run_dir),
                                            ticket_id=getattr(ticket, "id", ""), build=build,
                                            round_no=round_no, kinds=kinds, protected=protected)
    corrected = dict(getattr(specialists, "corrections", None) or {}) if specialists else {}
    # The objective checks, on the committed tree, the diff, the results above and
    # the suite run's recorded command.
    diff = getattr(build, "gate_diff", None) or getattr(build, "diff", None)
    inputs = criterion_checks.Inputs(
        tree=committed if committed.is_dir() else None,
        changed=list(getattr(diff, "files", ()) or ()) if diff is not None else None,
        results=results, sources={**sources, **named_files},
        commands=[{"command": str(getattr(tr, "command", "") or ""), "passed": bool(tr.passed),
                   "collected_nothing": bool(tr.collected_nothing),
                   "source": "Haskap's suite run on the candidate"}] if tr is not None else [],
        source=f"the candidate's committed tree ({getattr(build, 'candidate_id', '') or 'candidate'})")
    objective = {cid: criterion_checks.evidence_entry(cl, criterion_checks.run(cl, inputs))
                 for cid, cl in claims.items()}
    # The CAD facts a criterion states, from Haskap's CAD check of exactly this candidate's
    # commit (harness.cad.check; none from an earlier candidate's).
    from harness.cad import check as cad_check

    objective.update(cad_check.objective_entries(
        Path(run_dir), getattr(build, "commit_sha", "") or "", getattr(build, "candidate_id", ""),
        [(c.id, c.text) for c in criteria if due is None or c.id in due]))
    # A CAD criterion the check handed to the CAD Reviewer, or one the builder disputes for the
    # CAD Reviewer to decide: the 3D review's statement of this candidate is its evidence.
    execution = [*execution, *(
        {**execution_evidence.cad_review_row(Path(run_dir), build, cid), "criteria": [cid]}
        for cid, e in objective.items()
        if e.get("result") == "to_reviewer" or (e.get("result") == "disputed"
                                                and e.get("decides") == "review"))]
    out = assess(criteria, source=source, markers=markers, origins=origins, results=results,
                 checks=checks, reviews=reviews, untestable=untestable, links=links,
                 tests_ran=report is not None, note=note, static=static,
                 execution=execution, corrected=corrected, acceptance_ids=required,
                 kinds=kinds, objective=objective)
    for c in out.criteria:
        for e in c["evidence"]:
            if e["kind"] == "test" and e["test"].split("::", 1)[0] in moved:
                e["file"] = moved[e["test"].split("::", 1)[0]]
    out.collisions = collisions
    out.test_run = test_run
    return out


# Returns: Where a candidate's own test file runs when an acceptance test file has its path:
#   beside it as <stem>__own.py (__own2, ... when that is taken in the tree or by another file).
def own_name(rel: str, taken, tree: Path) -> str:
    p = PurePosixPath(rel)
    n = 1
    while True:
        name = str(p.with_name(f"{p.stem}__own{'' if n == 1 else n}{p.suffix}"))
        if name not in set(taken) and not (Path(tree) / name).exists():
            return name
        n += 1
