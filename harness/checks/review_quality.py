# harness/checks/review_quality.py
# Purpose: Decides whether a reviewer's answer is well-formed enough to count as a review (not a placeholder, about the change, observed).
# Used by: harness.review.blind (applies it, retries once, and stamps what still fails on the
#   verdict's `invalid`, which harness.decide.gate.unsubstantiated reads).
#   Moved from harness.decide.review_quality, kept there as a re-export of this module for the old
#   system until it is deleted.
# A well-formedness contract, not a judgement of substance. Malformed answers (no
# structured answer) are handled before this module. Incomplete: a structured answer that
# cannot be a review of this change (a placeholder, or a pass about nothing in the change
# or naming nothing it checked), decided from the text. Unobserved: a pass whose recorded
# tool activity shows nothing that touched the change, decided from the trace, never from
# the reviewer's account. Semantic correctness is decided nowhere: a review that meets this
# contract can be wrong, and approval is the backstop.
# Clauses: W, not a placeholder (at least MIN_CONTENT_WORDS distinct content words: a
# floor, not a length requirement). For passes only: S2, it names a changed file (path,
# name or stem) or an identifier from the diff's added or removed lines or the enclosing
# function or class; S3, it names at least one thing it checked; S4, recorded tool activity
# opened a changed file or ran a command whose text names the change (no record of tool
# activity at all always fails S4). S2 and S4's file test are skipped when the change names
# no files. Blocks are held to W only (claim and findings counted with the reasoning):
# invalidating a block can never let a change through, and a vague block only costs a round.
# Deterministic: the diff, the verdict and the exposure the trace recorded.

from __future__ import annotations

import builtins
import keyword
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath

MIN_CONTENT_WORDS = 3

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_']+")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_ENCLOSING = re.compile(r"\b(?:def|class|function|func|fn)\s+([A-Za-z_][A-Za-z0-9_]{2,})")
_STOP_WORDS = """
a an the and or but if then else of to in on at by for with from as is are was were be
been being it its this that these those there here i we you he she they me my our your
do does did done have has had not no yes so too very just also all any some such can
could would should will may might must looks look good fine ok okay lgtm seems seem
"""
_STOP = frozenset(_STOP_WORDS.split())
# Too common in code and prose to show a review is about *this* change.
_GENERIC = frozenset(keyword.kwlist) | frozenset(dir(builtins)) | frozenset({
    "self", "cls", "the", "and", "for", "not", "with", "this", "that", "test", "tests",
    "assert", "return", "def", "class", "import", "from", "none", "true", "false"})

INCOMPLETE, UNOBSERVED = "incomplete", "unobserved"


# The names a review of this diff could be expected to mention: changed files and
# identifiers from changed lines and enclosing definitions.
@dataclass(frozen=True)
class Change:
    files: tuple[str, ...]
    identifiers: frozenset[str]


# Returns: The Change of a unified diff: identifiers from added and removed lines (not
#   keywords, builtins or generic words) and function or class names from hunk headers and
#   context lines.
def change_of(patch: str, files: Iterable[str]) -> Change:
    idents: set[str] = set()
    for line in patch.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            idents |= {t for t in _IDENT.findall(line[1:]) if t.lower() not in _GENERIC}
        elif line.startswith((" ", "@@")):
            # The function or class a hunk sits in, from its header or context.
            idents |= set(_ENCLOSING.findall(line))
    return Change(files=tuple(files), identifiers=frozenset(idents))


# Returns: The lowercase words of two or more letters in `text` that are not stop words.
def content_words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text or "") if w.lower() not in _STOP}


# Returns: Each changed file's path, file name and stem (stems longer than 2 characters), lowercase.
def _file_names(change: Change) -> set[str]:
    names: set[str] = set()
    for f in change.files:
        p = PurePosixPath(f)
        names |= {f.lower(), p.name.lower()}
        if len(p.stem) > 2:
            names.add(p.stem.lower())
    return names


# Returns: True when the text names a changed file or contains a changed identifier.
def _names_the_change(text: str, change: Change) -> bool:
    lowered = text.lower()
    if any(n in lowered for n in _file_names(change)):
        return True
    return bool(set(_IDENT.findall(text)) & change.identifiers)


# Returns: True when recorded tool activity touched the change (clause S4): a viewed file
#   ending with a changed path or file name, or an observed command naming the change.
def touched_the_change(exposure, change: Change) -> bool:
    viewed = [str(v) for v in getattr(exposure, "files_viewed", ()) or ()]
    if any(v.endswith((f, "/" + PurePosixPath(f).name)) for v in viewed for f in change.files):
        return True
    return any(_names_the_change(c, change)
               for c in getattr(exposure, "observed_commands", ()) or ())


# Checks a reviewer's answer against the clauses.
# Inputs: verdict is "pass" or "block"; checked lists what it says it checked; claim and
#   findings count toward W for a block; exposure is the trace's record of its tool activity
#   (files_viewed, observed_commands), None when there is none.
# Returns: Every failed clause, prefixed with its category ("incomplete: W: ..."); () when
#   the answer counts as a review.
def invalid_reasons(*, verdict: str, reasoning: str, checked: Iterable[str] = (),
                    claim: str = "", findings: Iterable[str] = (),
                    exposure=None, change: Change) -> tuple[str, ...]:
    statement = " ".join([reasoning or "", *([claim or "", *findings] if verdict == "block"
                                              else [])])
    reasons = []
    words = len(content_words(statement))
    if words < MIN_CONTENT_WORDS:
        reasons.append(f"{INCOMPLETE}: W: a placeholder, not a review ({words} content "
                       f"word(s); at least {MIN_CONTENT_WORDS})")
    if verdict != "pass":
        return tuple(reasons)
    if change.files and not _names_the_change(statement, change):
        reasons.append(f"{INCOMPLETE}: S2: it names nothing in the change (no file it "
                       "touches, no identifier from its added or removed lines)")
    if not [c for c in checked if str(c).strip()]:
        reasons.append(f"{INCOMPLETE}: S3: the pass names nothing it checked")
    if exposure is None:
        reasons.append(f"{UNOBSERVED}: S4: no record of the reviewer's tool activity, so "
                       "nothing shows it looked at the change")
    elif change.files and not touched_the_change(exposure, change):
        reasons.append(f"{UNOBSERVED}: S4: its tool calls opened no changed file and ran "
                       "no command naming the change")
    return tuple(reasons)
