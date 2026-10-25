# harness/decide/criterion_kind.py
# Purpose: Classifies an acceptance criterion's text by fixed words as behaviour, a protected input kept unchanged, or a process aspect.
# Used by: harness.decide.criteria_plan, harness.ui.evidence_view (classify).
# The classification is recorded with the criterion (completeness: kind, aspects,
# evidence_path). protected: it names a path the task protects and says it stays unchanged;
# Haskap enforces that itself, so its evidence is Haskap's record (content hashes at the
# base and on the candidate, and the gate's protected_files rule:
# execution_evidence.protected_row), never a repository test. scope: it says only named
# files change; the recorded diff shows it. process: it names a closed aspect (delegation,
# review, replication, checkpoint, dependencies), shown only by the run's execution records;
# an aspect without a record rule (checkpoint) leaves the criterion without an evidence path
# (Haskap's gap, never the builder's). behaviour: everything else, shown by tests and
# measured checks. The words are few and explicit, so a loose word does not make a behaviour
# criterion a process one; the matched phrase is recorded so the classification can be
# disputed. This applies only to criteria whose task states no evidence
# (harness.decide.criteria_plan). Deterministic.

from __future__ import annotations

import re
from collections.abc import Iterable

PROCESS_RULE = (
    "A criterion is about how the work was done when it names one of: delegation (delegate, "
    "delegated, delegation, a nested lead), review (independent review, independently "
    "reviewed, reviewed by, code review, peer review), replication (replicate, replicated, "
    "replication), no new or third-party dependencies, or a checkpoint. It is shown only by "
    "the run's records (delegation records; the dependency changes and the dependency check; "
    "replication measurements; "
    "the reviews recorded for the candidate, or for each milestone's candidate when it says "
    "each), never by a repository test. A criterion that names a protected input and says it "
    "stays unchanged is shown by Haskap's protected-input check: the file's content hash at "
    "the task base and on the candidate, and the final checks' protected_files rule.")

ASPECTS: dict[str, re.Pattern] = {
    "delegation": re.compile(r"\bdelegat(?:e|ed|es|ing|ion|ions)\b|\bnested\s+lead", re.IGNORECASE),
    "review": re.compile(r"\bindependent(?:ly)?\s+review\w*|\bindependently\s+reviewed\b|"
                         r"\breviewed\s+(?:by|independently)\b|\b(?:code|peer)\s+review\w*", re.IGNORECASE),
    "replication": re.compile(r"\breplicat(?:e|ed|es|ing|ion|ions)\b", re.IGNORECASE),
    "checkpoint": re.compile(r"\bcheckpoint(?:s|ed|ing)?\b", re.IGNORECASE),
    # "no third-party dependencies", "introduces no new dependencies": the
    # dependency records show it (a criterion's own words, never a guess at
    # what a test of it would do).
    "dependencies": re.compile(r"\b(?:no|without|zero)\s+(?:new\s+|added\s+|third[- ]party\s+|"
                               r"external\s+)*(?:dependenc(?:y|ies)|packages)\b", re.IGNORECASE),
}
# Aspects Haskap has a record rule for (harness.decide.execution_evidence).
# A task that states its evidence (harness.decide.criteria_plan) is not read by
# these words at all; they classify only criteria with no stated evidence.
RULED = frozenset({"delegation", "review", "replication", "dependencies"})
# "for each milestone / every increment": the review is asked of each one.
# Also "the milestones proceed in order, each verified and reviewed".
EACH = re.compile(r"\b(?:each|every)\b[^.;]{0,60}?\b(?:milestones?|increments?|steps?|stages?)\b|"
                  r"\b(?:milestones|increments|steps|stages)\b[^.;]{0,60}?\b(?:each|every\s+one)\b",
                  re.IGNORECASE)
UNCHANGED = re.compile(
    r"\b(?:un(?:changed|modified|altered|touched|edited)|intact|"
    r"(?:is|are|be|was|were|being|gets?|got)?\s*not\s+(?:be\s+)?(?:changed|modified|altered|"
    r"touched|edited|rewritten)|"
    r"(?:must|may|should|will|does|do)\s+not\s+(?:be\s+)?(?:change|modify|alter|touch|edit)\w*|"
    r"never\s+(?:changes?|changed|modified|touched|edited)|"
    r"(?:remains?|stays?|kept|left|is\s+kept)\s+(?:as\s+(?:it\s+)?is|the\s+same|unchanged|"
    r"identical|byte[- ]identical))", re.IGNORECASE)


# Returns: The protected paths (or files under a protected folder) the text names, as written.
def _named_paths(text: str, protected: Iterable[str]) -> list[str]:
    out = []
    for raw in protected or ():
        p = str(raw).strip().strip("/")
        if not p:
            continue
        hit = re.search(r"(?<![\w./-])" + re.escape(p) + r"(?:/[\w./-]+)?(?![\w-])", text)
        if hit:
            named = hit.group(0).rstrip(".")
            if named not in out:
                out.append(named)
    return out


# "Only README.md changes", "only README.md and docs/ are changed": the change
# may touch nothing else (``scope``, the recorded diff shows it).
SCOPE = re.compile(r"\bonly\s+(?P<what>[`'\"]?[\w./-]+[`'\"]?(?:\s*(?:,|\band\b)\s*[`'\"]?"
                   r"[\w./-]+[`'\"]?)*)\s+(?:changes?|is\s+changed|are\s+changed|is\s+modified|"
                   r"are\s+modified|may\s+change)\b", re.IGNORECASE)
_PATHISH = re.compile(r"[\w-]+(?:/[\w.-]*)*\.[A-Za-z0-9]+|[\w.-]+/(?:[\w.-]+/?)*")


# Classifies one criterion's text.
# Inputs: protected are the task's protected paths.
# Returns: {"kind", "aspects", "paths", "scope_paths", "said", "each", "evidence_path"}: every
#   part it states is an aspect, all required; kind is behaviour (none), protected (that
#   alone) or process (any other); said is the matched phrases; each is set for a review asked
#   of every milestone; evidence_path is False when an aspect has no record rule or a scope
#   names no files.
def classify(text: str, protected: Iterable[str] = ()) -> dict:
    text = text or ""
    aspects: list[str] = []
    said: list[str] = []
    paths = _named_paths(text, protected)
    unchanged = UNCHANGED.search(text)
    if paths and unchanged:
        aspects.append("protected")
        said.append(unchanged.group(0).strip())
    scope = SCOPE.search(text)
    scope_paths = [m.group(0).strip("`'\"").rstrip("/") for m in
                   _PATHISH.finditer(scope.group("what"))] if scope else []
    if scope:
        aspects.append("scope")
        said.append(scope.group(0).strip())
    for a, rx in ASPECTS.items():
        m = rx.search(text)
        if m:
            aspects.append(a)
            said.append(m.group(0))
    if not aspects:
        return {"kind": "behaviour", "aspects": [], "paths": [], "scope_paths": [], "said": "",
                "each": False, "evidence_path": True}
    ruled = set(aspects) - {"protected", "scope"} <= RULED and (not scope or bool(scope_paths))
    return {"kind": "protected" if aspects == ["protected"] else "process", "aspects": aspects,
            "paths": paths if "protected" in aspects else [], "scope_paths": scope_paths,
            "said": "; ".join(said), "each": bool(EACH.search(text)) if "review" in aspects else False,
            "evidence_path": ruled}
