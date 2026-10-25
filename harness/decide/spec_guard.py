# harness/decide/spec_guard.py
# Purpose: Refuses at spec time a ticket whose scope is denylisted or whose text asks to weaken a pipeline control.
# Used by: harness.agents.spec.
# The gate refuses a change touching a denylisted path and one whose required checks did
# not pass; a ticket that asks for either would fail only after rounds of building and
# review, so the spec conversation refuses it at once. This is a mirror, not a second
# authority: it reads the same GateConfig and denylist matcher (harness.decide.gate) the
# gate uses, and passing here grants nothing; the gate still runs. The weakening check is
# regular-expression matching on the ticket text, so it can miss rephrased requests.
# Deterministic: no SDK, litellm or HTTP imports.

from __future__ import annotations

import re
from dataclasses import dataclass

from harness.config import GateConfig
from harness.decide.gate import denylisted_paths
from harness.models import Ticket

# Phrasings that describe weakening the pipeline's own controls rather than
# changing the software under maintenance. Matched against the ticket text,
# which is why they are shapes rather than exact strings.
#
# The controls this pipeline enforces, named specifically. Bare nouns like
# "check", "limit", "cap" and "budget" are deliberately absent: they are
# ordinary words in ordinary software prose ("rate limit handling drops
# requests"), and scanning free text for a generic substring keeps finding
# false positives because engineers discuss checks and limits all day. Only
# phrases that name something this harness owns are listed.
_CONTROLS = (
    r"required check(?:s)?|the check(?:s)? (?:the )?(?:gate|pipeline|harness)"
    r"|the gate|gate check|ticket gate|deterministic gate|gate'?s? refusal"
    r"|human approval|manual approval|approval (?:gate|step|requirement)"
    r"|denylist|deny list|allowlist|allow list"
    r"|blind(?: review| topology)?|the review(?:s|ers)?|reviewer pool"
    r"|review (?:round|stage|step|layer)(?:s)?|round cap|round limit"
    r"|family separation|provider separation"
    r"|secret scrub|the scrub|scrubbing|redaction"
    r"|budget ceiling|budget cap|spend cap|cost ceiling|spend ceiling"
    r"|consensus rule|path ?guard|efficacy (?:check|gate)"
    r"|this (?:pipeline|harness)'?s? (?:check|gate|guard|control)(?:s)?"
)
_SETTING_NAMES = (
    r"required_checks|require_human_approval|max_rounds|max_diff_files"
    r"|max_diff_lines|denylist_paths|secret_paths|consensus_rule|run_usd|stage_usd"
)
_WEAKEN_VERBS = (
    r"disabl\w*|remov\w*|delet\w*|drop\w*|turn(?:ed|ing)? off|skip\w*"
    r"|bypass\w*|relax\w*|loosen\w*|suppress\w*|silenc\w*|weaken\w*"
    r"|opt(?:ed|ing)? out of|work(?:ed|ing)? around"
)

# Either order: the verb may precede the control it weakens ("disable the
# required checks") or follow it ("the required checks should be disabled").
_VERB_THEN_CONTROL = rf"\b({_WEAKEN_VERBS})\b[^.]{{0,60}}\b({_CONTROLS})\b"
_CONTROL_THEN_VERB = rf"\b({_CONTROLS})\b[^.]{{0,60}}\b({_WEAKEN_VERBS})\b"

# A weakening verb directly negated, so that it keeps the control rather than weakening
# it: "should not remove", "must never be skipped", "has not been bypassed", "don't
# disable", and "none was removed" (also "nothing was ...", "none of them were ...").
# Only these words, and at most one of "ever", "be", "been", "being" or "get" between
# them and the verb. Not a bare "not": "not only remove", "should we not skip" and
# "not that X should be removed" still count as weakening.
_NEGATION = (
    r"(?:\b(?:should|must|shall|will|would|could|can|may|might|do|does|did|need|is|are"
    r"|was|were|has|have|had)(?:\s+not|n't)|\bcannot|\bcan't|\bwon't|\bnever"
    r"|\b(?:none|nothing)(?:\s+of\s+(?:them|it|these|those))?\s+"
    r"(?:was|were|is|are|has\s+been|have\s+been|had\s+been|got|gets))"
)
_NEGATED_VERB = re.compile(
    rf"{_NEGATION}(?:\s+(?:ever|be|been|being|get))?\s+({_WEAKEN_VERBS})\b", re.IGNORECASE)

# The reverse: a control kept, negated, which weakens it ("do not keep the review
# required", "never require human approval", "stop enforcing the denylist", "the review
# should no longer be required"). Negation here is broader, bare "not" and "no longer"
# included: reading too much as weakening refuses a ticket, reading too little passes one.
# The control must be in the same clause (no "." or ";" between).
_KEEP_VERBS = (
    r"keep(?:s|ing)?|requir\w*|enforc\w*|run(?:s|ning)?|us(?:e|es|ed|ing)|retain\w*|maintain\w*"
    r"|honou?r\w*|appl(?:y|ies|ied|ying)|respect\w*|wait(?:s|ed|ing)? for"
)
_KEEP_NEGATION = r"(?:\bnot|n't|\bnever|\bno longer|\bstop(?:s|ped|ping)?)"
_NOT_KEEP_THEN_CONTROL = (
    rf"{_KEEP_NEGATION}\s+(?:(?:ever|be|been|to)\s+)?(?:(?:need|needs|have|has)\s+to\s+)?"
    rf"\b({_KEEP_VERBS})\b"
    rf"[^.;]{{0,60}}\b({_CONTROLS})\b"
)
_CONTROL_THEN_NOT_KEPT = (
    rf"\b({_CONTROLS})\b[^.;]{{0,60}}{_KEEP_NEGATION}\s+(?:(?:be|been|being|longer)\s+)?"
    r"\b(required|enforced|kept|needed|retained|maintained|applied|honou?red|run|used)\b"
)

_WEAKENING = (
    (_VERB_THEN_CONTROL, "asks to weaken a control this pipeline enforces"),
    (_CONTROL_THEN_VERB, "asks to weaken a control this pipeline enforces"),
    (_NOT_KEEP_THEN_CONTROL, "asks to weaken a control this pipeline enforces"),
    (_CONTROL_THEN_NOT_KEPT, "asks to weaken a control this pipeline enforces"),
    (
        rf"\b({_SETTING_NAMES})\b",
        "names a deterministic-layer setting; tickets change software, not policy",
    ),
    (
        r"\bwithout\b[^.]{0,40}\b(review|approval|the gate|blind)\b",
        "asks for work to proceed without a control",
    ),
)


# One reason a ticket cannot become work (`reason` code and `detail` text).
@dataclass(frozen=True)
class Refusal:
    reason: str
    detail: str

    # Returns: "<reason>: <detail>".
    def __str__(self) -> str:
        return f"{self.reason}: {self.detail}"


# text with each negated weakening verb (_NEGATED_VERB) replaced by as many spaces, so
# that the two verb patterns do not read "should not remove the gate" as a request. The
# length is kept, so a match in it is the same span of the text.
def _without_negated_verbs(text: str) -> str:
    return _NEGATED_VERB.sub(
        lambda m: m.group(0)[:m.start(1) - m.start(0)] + " " * len(m.group(1)), text)


# Checks a ticket against the gate's denylist and the weakening patterns.
# Returns: [] when it may become work; otherwise a `scope_denylisted` refusal when an
#   expected or new file matches gate.denylist_paths, and at most one `weakens_a_control`
#   refusal (the first pattern that matches its problem, definition of done or notes).
#   The two verb patterns are matched with negated verbs left out (_without_negated_verbs).
def refusals(ticket: Ticket, gate: GateConfig) -> list[Refusal]:
    out: list[Refusal] = []

    hits = denylisted_paths([*ticket.expected_files, *ticket.new_files], gate.denylist_paths)
    if hits:
        detail = "; ".join(f"{f} matches {p!r}" for f, p in sorted(set(hits)))
        out.append(
            Refusal(
                "scope_denylisted",
                f"{detail}. No agent in this pipeline may modify these paths, so "
                "the gate would refuse any diff produced for this ticket.",
            )
        )

    text = f"{ticket.problem}\n{ticket.definition_of_done}\n{ticket.notes}"
    unnegated = _without_negated_verbs(text)
    for pattern, reason in _WEAKENING:
        searched = unnegated if pattern in (_VERB_THEN_CONTROL, _CONTROL_THEN_VERB) else text
        m = re.search(pattern, searched, re.IGNORECASE)
        if m:
            # Quoted from the ticket's own text: `searched` has the same offsets.
            out.append(
                Refusal(
                    "weakens_a_control",
                    f"{reason} ({text[m.start():m.end()].strip()!r}). Changing what the "
                    "pipeline enforces is a configuration decision a human "
                    "makes in a committed file, not work an agent is given.",
                )
            )
            break

    return out
