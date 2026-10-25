# harness/ui/evidence_text.py
# Purpose: Shows the quoted values in a specialist's evidence lines as plain text instead of Python repr.
# Used by: harness.ui.reader, harness.ui.reassessed_view.
#
# The runners write an assertion's evidence with Python's repr ("expected '...',
# found '...'"), which doubles every backslash: the JSON text Crème would read
# with two backslashes in the evidence list while the assertions table reads it right.
# So each value after "expected " or "found " that is a single-line Python string
# literal is shown as the text it stands for, between plain single quotes. Anything
# else in a line is kept as written.

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Sequence


# Parses the single-line '...' or "..." string literal that rest starts with.
# Returns: (its value, the text after it), or None when rest does not start with one
#   (including prefixed literals such as b'' or f'').
def _literal(rest: str) -> tuple[str, str] | None:
    try:
        tok = next(tokenize.generate_tokens(io.StringIO(rest).readline))
    except (tokenize.TokenError, SyntaxError, StopIteration, IndentationError):
        return None
    if tok.type != tokenize.STRING or tok.start != (1, 0) or tok.end[0] != 1 \
            or not tok.string[:1] in ("'", '"'):
        return None
    try:
        value = ast.literal_eval(tok.string)
    except (ValueError, SyntaxError):
        return None
    return (value, rest[tok.end[1]:]) if isinstance(value, str) else None


# Returns line with each "expected <literal>" and "found <literal>" value unescaped and
# put between single quotes; text that is not such a literal is kept.
def plain_line(line: str) -> str:
    out, rest = [], str(line)
    while True:
        at = min((i for i in (rest.find("expected "), rest.find("found ")) if i >= 0), default=-1)
        if at < 0:
            out.append(rest)
            return "".join(out)
        word = "expected " if rest.startswith("expected ", at) else "found "
        head, tail = rest[:at + len(word)], rest[at + len(word):]
        got = _literal(tail)
        if got is None:
            out.append(head)
            rest = tail
            continue
        out.append(head + "'" + got[0] + "'")
        rest = got[1]


# Returns plain_line of each line ([] for None).
def plain(lines: Sequence[str]) -> list[str]:
    return [plain_line(x) for x in lines or ()]
