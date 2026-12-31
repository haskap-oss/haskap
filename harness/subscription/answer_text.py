# harness/subscription/answer_text.py
# Purpose: Takes a role's JSON answer out of a final message with words around it, only when it is unambiguous.
# Used by: harness.subscription.kimi_runtime.
# A role on a plan runtime answers with one JSON object as its final message.
# Kimi Code's models often write a sentence before it or a short remark after
# it in the same step. Read strictly, such a message holds no answer and the
# role would be asked again (one more request carrying the whole conversation).
# ``find`` takes the answer only when there is no doubt which text it is: it
# stands on its own (a fenced untagged or ``json`` block, or an object that
# starts and ends a line; never JSON inside a sentence), it is the only distinct
# object, it is the last block with at most a short remark after it, and the
# words just before it do not present it as an example. Whether it is the
# role's answer is for the response schema to say; nothing is
# filled in or repaired here. Otherwise the caller may ask once more for only the
# JSON. The rules are Rust (harness/platform/shared/native/src/subscription/answer_text.rs).

from __future__ import annotations

from dataclasses import dataclass

from harness.platform import native

_RULES = native.part("answer_text")


# Result of ``find``: ``answer`` (the JSON text as written) with the words
# ``before`` and ``after`` it, or ``why`` there is no answer (``answer`` empty).
@dataclass(frozen=True)
class Found:
    answer: str = ""
    before: str = ""
    after: str = ""
    why: str = ""


# Finds the one JSON object ``text`` gives as its answer, under the rules above.
# Returns: Found with ``answer``, ``before`` and ``after``; or Found with only
#   ``why`` when there is no unambiguous answer, including when a fenced json block
#   or a line-starting object does not parse.
# Errors: Does not raise on malformed JSON.
def find(text: str) -> Found:
    return Found(*_RULES.find(text or ""))
