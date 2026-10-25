# harness/decide/junit.py
# Purpose: Parses a JUnit XML report and counts which of its test cases belong to one witness test file.
# Used by: harness.decide.{completeness,criterion_checks,evidence}, harness.loop.repair.
# The runner's exit code alone cannot say whether a given test failed: pytest exits 1 when
# any collected test fails, and a witness that never ran (wrong path, import error,
# skipped) looks like one that passed. The report names every case that ran, with its file
# and how it ended, so the re-run can answer whether the reviewer's test ran and failed.
# pytest is asked for the xunit1 family, which writes a `file` attribute on each case
# (relative to --rootdir, pinned to the snapshot); that attribute is the attribution.
# Without it, only an exact match of the witness's dotted module path with `classname` (a
# module-level test) or `name` (a module that failed to collect) is accepted, and such cases
# are counted in Attribution.attributed_without_file. The report is trusted only as far as
# the process that wrote it: nothing here can tell a report pytest wrote from one code in the
# candidate's tree wrote to the same path (see harness.decide.evidence). Standard library
# only; reads the one file.

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

CaseStatus = Literal["passed", "failed", "error", "skipped"]


# The report is missing, unreadable, empty, not well-formed XML or not a JUnit document.
class MalformedReport(ValueError):
    pass


# One <testcase>: its classname, name, file attribute, status and message (up to 200 characters).
@dataclass(frozen=True)
class TestCase:
    classname: str
    name: str
    file: str
    status: CaseStatus
    message: str = ""


# Every test case of one report.
@dataclass(frozen=True)
class Report:
    cases: tuple[TestCase, ...]

    # Returns: The number of cases with this status.
    def count(self, status: CaseStatus) -> int:
        return sum(1 for c in self.cases if c.status == status)


# The report's cases split into the witness's and everyone else's, counted by status.
@dataclass(frozen=True)
class Attribution:
    witness_cases: int
    witness_passed: int
    witness_failed: int
    witness_errored: int
    witness_skipped: int
    other_cases: int
    other_failed: int
    other_errored: int
    # Witness cases matched by exact classname/name rather than by the
    # ``file`` attribute the runner was asked to write. Zero in a normal
    # xunit1 report; non-zero means the attribution rested on the fallback.
    attributed_without_file: int = 0


# Returns: (status, message) of a case: error outranks failure (a case that errored in setup
#   did not run its body), then failure, then skipped; otherwise passed.
def _status(case: ET.Element) -> tuple[CaseStatus, str]:
    # Error outranks failure: a case that errored in setup did not run its
    # body, whatever else the element carries.
    for tag, status in (("error", "error"), ("failure", "failed"),
                        ("skipped", "skipped")):
        child = case.find(tag)
        if child is not None:
            return status, (child.get("message") or "")[:200]
    return "passed", ""


# Reads every <testcase> of a JUnit report.
# Returns: The Report.
# Errors: MalformedReport when the file cannot be read, is empty, is not well-formed XML, or
#   its root is not testsuites/testsuite (an XML file at the path is not evidence that the
#   runner wrote one).
def parse_report(path: Path) -> Report:
    try:
        text = Path(path).read_bytes()
    except OSError as exc:
        raise MalformedReport(f"no report at {path}: {exc}") from exc
    if not text.strip():
        raise MalformedReport(f"the report at {path} is empty")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise MalformedReport(f"the report at {path} is not well-formed XML: {exc}") from exc
    if root.tag not in ("testsuites", "testsuite"):
        raise MalformedReport(
            f"the report at {path} has root <{root.tag}>, not a JUnit testsuite"
        )
    cases = []
    for el in root.iter("testcase"):
        status, message = _status(el)
        cases.append(TestCase(
            classname=el.get("classname") or "",
            name=el.get("name") or "",
            file=el.get("file") or "",
            status=status,
            message=message,
        ))
    return Report(cases=tuple(cases))


# Returns: A posix path as a dotted module path without its suffix.
def _dotted(path: PurePosixPath) -> str:
    return ".".join(path.with_suffix("").parts)


# Decides whether a case came from the witness file.
# Inputs: witness is the test's path relative to the runner's rootdir, in posix form.
# Returns: With a `file` attribute, whether it equals the witness path. Without it, only an
#   exact match: classname equal to the dotted module path, or an empty classname with
#   name equal to it. A test in a class in a fileless report is not attributed (it would be
#   ambiguous): that can lose a real attribution, never invent one.
def belongs_to(case: TestCase, witness: str) -> bool:
    target = PurePosixPath(witness)
    if case.file:
        return PurePosixPath(case.file) == target
    dotted = _dotted(target)
    if not dotted:
        return False
    return case.classname == dotted or (not case.classname and case.name == dotted)


# Returns: The report's cases counted by status, split by belongs_to into the witness's and
#   the rest, with the number attributed without a file attribute.
def attribute(report: Report, witness: str) -> Attribution:
    mine = [c for c in report.cases if belongs_to(c, witness)]
    rest = [c for c in report.cases if not belongs_to(c, witness)]

    # Returns: The number of cases with this status.
    def n(cases: list[TestCase], status: CaseStatus) -> int:
        return sum(1 for c in cases if c.status == status)

    return Attribution(
        witness_cases=len(mine),
        witness_passed=n(mine, "passed"),
        witness_failed=n(mine, "failed"),
        witness_errored=n(mine, "error"),
        witness_skipped=n(mine, "skipped"),
        other_cases=len(rest),
        other_failed=n(rest, "failed"),
        other_errored=n(rest, "error"),
        attributed_without_file=sum(1 for c in mine if not c.file),
    )
