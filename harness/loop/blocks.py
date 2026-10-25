# harness/loop/blocks.py
# Purpose: Classifies a loop's judged block (review, check, test, reproduction) from its recorded words.
# Used by: harness.loop.engine, harness.ui.context_view, harness.ui.execution.
#
# Gives a judged block's kind from its recorded words, so the ledger's detector
# and the pages' headings agree: a block whose witness reproduced is evidence,
# never "a claim without evidence". The judge (harness.loop.judge) writes each
# block as one line: "the <role> review blocked: <reasoning> (its witness
# <outcome>) [witness: ...]" for a review, "gate check <name> failed: <detail>" for
# a gate check; the engine writes "Required test failed: <test>" or "Required test
# has no result: <test>" for an acceptance test, and the repair workflow
# "Reproduction refused: ..." or "Not reproduced: ...". detector_for gives the
# detector each deserves, and the pages read them through parse. Only a
# review whose witness Haskap re-ran and saw fail as claimed (reproduced) is
# evidence-backed; a failed check or test is a result, not a claim.

from __future__ import annotations

import re

# The judge's words for a review's block (harness.loop.judge.judge).
_REVIEW = re.compile(r"^the (?P<role>[a-z_]+) review blocked:\s*(?P<said>.*)$", re.DOTALL)
_WITNESS = re.compile(r"\(its witness (?P<outcome>[a-z_]+)\)")
_CHECK = re.compile(r"^gate check (?P<check>\S+) failed:\s*(?P<said>.*)$", re.DOTALL)
_TEST = re.compile(r"^Required test (?P<how>failed|has no result): (?P<test>.+)$", re.DOTALL)
# Diagnose and repair's reproduction check (harness.loop.repair.check_reproduction):
# "Reproduction refused: <why>" (refused as given, never run) or "Not
# reproduced: <why>".
_REPRO = re.compile(r"^(?P<head>Reproduction refused|Not reproduced):\s*(?P<said>.*)$", re.DOTALL)

# The evidence re-run's outcomes (harness.models.EvidenceOutcome).
REPRODUCED = "reproduced"


# Parses one block's words.
# Returns: {kind, role, witness, check, test, said}; kind is review, check, test_failed,
#   test_no_result, reproduction (with refused true when it was refused as given and never
#   run) or other; witness is the outcome the words record ("" when none).
def parse(detail: str) -> dict:
    text = str(detail or "").strip()
    m = _REPRO.match(text)
    if m:
        return {"kind": "reproduction", "role": "", "witness": "", "check": "", "test": "",
                "said": m["said"].strip(), "refused": m["head"] == "Reproduction refused"}
    m = _REVIEW.match(text)
    if m:
        said = m["said"]
        w = _WITNESS.search(said)
        reasoning = said[:w.start()] if w else said.split(" [witness:", 1)[0]
        return {"kind": "review", "role": m["role"], "witness": w["outcome"] if w else "",
                "check": "", "test": "", "said": reasoning.strip()}
    m = _CHECK.match(text)
    if m:
        return {"kind": "check", "role": "", "witness": "", "check": m["check"], "test": "",
                "said": m["said"].strip()}
    m = _TEST.match(text)
    if m:
        return {"kind": "test_failed" if m["how"] == "failed" else "test_no_result", "role": "",
                "witness": "", "check": "", "test": m["test"].strip(), "said": ""}
    return {"kind": "other", "role": "", "witness": "", "check": "", "test": "", "said": text}


# Returns the ledger detector a block's words deserve: review_finding for a review whose
# witness reproduced; check_failed for a failed gate check, a failed required test or a
# reproduction check; unsupported_claim otherwise (a review without a reproduced witness,
# a test with no result, other words).
def detector_for(detail: str) -> str:
    p = parse(detail)
    if p["kind"] == "review":
        return "review_finding" if p["witness"] == REPRODUCED else "unsupported_claim"
    if p["kind"] in ("check", "test_failed", "reproduction"):
        return "check_failed"
    return "unsupported_claim"
