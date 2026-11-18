# harness/decide/scope_fidelity.py
# Purpose: Sends back a Task Planner proposal that defers part of the requested work without saying so under limitations.
# Used by: harness.agents.spec.
# The Task Planner's prompt says to keep the requested scope; this check holds it to that.
# A proposal that defers part of the work (later tickets, a later version, "for now",
# "start with 4-6 types") must say so in its `limitations`; otherwise it is sent back with
# the reason like any other ticket problem, quoting the person's words when they asked
# for the complete work in one ticket. Nothing here judges whether a limitation is
# genuine: that is for the person to read. Matching is by regular expression only.
# Deterministic: no model calls.

from __future__ import annotations

import re

from harness.models import Ticket

# What a person says when they want everything in this one ticket.
_COMPLETE = re.compile(
    r"one[- ]?shot|\bfull(?:y)? implement|\bcomplete implementation|\bimplement (?:it |this )?"
    r"(?:fully|completely|in full)|\b(?:first|one|single|this) ticket should cover|"
    r"\ball (?:of it|at once|in one)|\beverything in (?:one|a single)|"
    r"\bin (?:one|a single) (?:go|ticket|pass|run)\b|\bthe whole thing\b|\bend[- ]to[- ]end\b",
    re.IGNORECASE)

# What a proposal says when it does less now and the rest later.
_DEFERS = re.compile(
    r"\b(?:later|future|follow[- ]?up|subsequent|separate|next|another) (?:tickets?|tasks?|"
    r"versions?|phases?|iterations?|steps?|runs?|PRs?)\b|"
    r"\badd(?:ed|ing)? (?:more|the rest|others?|further \w+)(?: \w+)? (?:later|afterwards|"
    r"in (?:a )?later)|\b(?:more|the rest|others?|remaining \w+) (?:can|could|will) (?:be added|"
    r"come|follow) later\b|\bfor now\b|\bfirst (?:version|cut|pass|iteration)\b|\bphase (?:1|one)\b|"
    r"\bMVP\b|\bstart(?:ing)? with (?:a |the )?(?:subset|few|handful|small set|\d+\s*(?:[-–]\s*\d+)?)\b",
    re.IGNORECASE)


# Returns: The person's words asking for the complete work in one ticket (from the
#   session's human turns, then its objective), or "".
def asked_for_everything(session) -> str:
    for t in getattr(session, "turns", None) or []:
        if t.who == "human":
            m = _COMPLETE.search(t.text)
            if m:
                return m.group(0)
    m = _COMPLETE.search(getattr(session, "objective", "") or "")
    return m.group(0) if m else ""


# Returns: The proposal's words that put part of the work off (the match with up to 60
#   characters before and 40 after, from the problem, definition of done, notes or the
#   reply), or "".
def deferral(ticket: Ticket, reply: str = "") -> str:
    for text in (ticket.problem, ticket.definition_of_done, ticket.notes, reply):
        m = _DEFERS.search(text or "")
        if m:
            start = max(0, m.start() - 60)
            return " ".join((text or "")[start:m.end() + 40].split())
    return ""


# Checks a proposal for unstated scope reduction.
# Inputs: session is the spec session; reply is the planner's reply text, searched with the ticket.
# Returns: [] when the ticket has limitations or defers nothing; otherwise one
#   "scope_reduced: ..." problem line.
def problems(session, ticket: Ticket, reply: str = "") -> list[str]:
    if ticket.limitations:
        return []
    found = deferral(ticket, reply)
    if not found:
        return []
    asked = asked_for_everything(session)
    head = (f"the person asked for the complete work in one ticket ({asked!r}), but this "
            if asked else "this ")
    return [(f"scope_reduced: {head}proposal puts part of it off ({found!r}) without saying "
             "so under limitations. Cover the whole request in this ticket; where part of it "
             "genuinely cannot be done here, say what and why in one short sentence under "
             "limitations, and in your reply.")]
