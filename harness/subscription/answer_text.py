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
# role's answer is for the response schema to say (``schema.parse``); nothing is
# filled in or repaired here. Otherwise the caller asks once more for only the
# JSON (``plan_role.ANSWER_ONLY``).

from __future__ import annotations

import json
import re
from dataclasses import dataclass

# A fenced block: its tag (a language, or none) and its text.
_FENCE = re.compile(r"^[ \t]*```([A-Za-z0-9_+.-]*)[ \t]*\r?\n(.*?)\r?\n[ \t]*```[ \t]*$",
                    re.MULTILINE | re.DOTALL)
# An object written straight into the message: a line that begins with "{".
_OPEN = re.compile(r"^\{", re.MULTILINE)
# Words that present what follows as an example, not as the answer.
EXAMPLE = re.compile(r"\b(?:for example|for instance|e\.g\.|example|such as|something like|"
                     r"like this|sample|template|would look like|placeholder)\b", re.IGNORECASE)
# What may follow the answer: a short remark, with no code and no other JSON.
AFTER_CHARS = 300
# How much of the words before the answer is read for an example's words: the
# end of its last paragraph.
BEFORE_CHARS = 200


# Result of ``find``: ``answer`` (the JSON text as written) with the words
# ``before`` and ``after`` it, or ``why`` there is no answer (``answer`` empty).
@dataclass(frozen=True)
class Found:
    answer: str = ""
    before: str = ""
    after: str = ""
    why: str = ""


# Whether two JSON values are equal, ignoring key order.
def _same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


# Finds the one JSON object ``text`` gives as its answer, under the rules above.
# Returns: Found with ``answer``, ``before`` and ``after``; or Found with only
#   ``why`` when there is no unambiguous answer, including when a fenced json block
#   or a line-starting object does not parse.
# Errors: Does not raise on malformed JSON.
def find(text: str) -> Found:
    t = text or ""
    blocks: list[tuple[int, int, str, object]] = []
    fenced: list[tuple[int, int]] = []
    for m in _FENCE.finditer(t):
        fenced.append((m.start(), m.end()))
        tag, body = m.group(1).lower(), m.group(2)
        if tag not in ("", "json") or (tag == "" and not body.lstrip().startswith("{")):
            continue                    # code of another kind, not an answer
        try:
            value = json.loads(body)
        except ValueError:
            return Found(why="a JSON block in it does not parse")
        blocks.append((m.start(), m.end(), body.strip(), value))
    decoder = json.JSONDecoder()
    for m in _OPEN.finditer(t):
        at = m.start()
        if any(a <= at < b for a, b in fenced) or any(a <= at < b for a, b, _t, _v in blocks):
            continue
        try:
            value, end = decoder.raw_decode(t, at)
        except ValueError:
            return Found(why="a JSON object in it does not parse")
        line_end = t.find("\n", end)
        if t[end:line_end if line_end >= 0 else len(t)].strip():
            continue                    # words go on after it on its line: part of a sentence
        blocks.append((at, end, t[at:end], value))
    objects = sorted((b for b in blocks if isinstance(b[3], dict)), key=lambda b: b[0])
    if not objects:
        return Found(why="no JSON object stands on its own in it")
    if any(not _same(o[3], objects[-1][3]) for o in objects):
        return Found(why=f"it holds {len(objects)} different JSON objects")
    start, end, answer, _value = objects[-1]
    if any(b[0] > start for b in blocks):
        return Found(why="other JSON follows the answer")
    after = t[end:].strip()
    if len(after) > AFTER_CHARS or "```" in after or "{" in after:
        return Found(why="more than a short remark follows the JSON")
    before = t[:start].rstrip()
    first = objects[0][0]
    lead = t[:first].rstrip().rsplit("\n\n", 1)[-1][-BEFORE_CHARS:]
    if EXAMPLE.search(lead):
        return Found(why="the words before the JSON give it as an example")
    return Found(answer=answer, before=before.strip(), after=after)
