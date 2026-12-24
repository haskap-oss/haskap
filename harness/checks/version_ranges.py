# harness/checks/version_ranges.py
# Purpose: Which release of a package a dependency's version rule would install: the newest one it allows.
# Used by: harness.checks.packages.
# Reads the rules of requirement files, pyproject.toml, package.json, Cargo.toml and Gemfile as one small
# language of comparisons. What it does not understand is said (Unread), never guessed.

from __future__ import annotations

import operator
import re

_VERSION = re.compile(r"^[vV=]*(?:(\d+)!)?(\d+(?:\.\d+)*)(.*)$")
# What follows the numbers of a release that is not a trial one: build metadata, and Python's
# post-releases.
_FINAL = re.compile(r"^(\+.*|[.\-_]?(post|rev|r)[.\-_]?\d*(\+.*)?)?$", re.IGNORECASE)
_OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "=": operator.eq,
        "!=": operator.ne}
_TERM = re.compile(r"\s*(===|~=|~>|==|>=|<=|!=|[<>=^~])?\s*([^\s,<>=!~^|]+)\s*,?")
_WILD = re.compile(r"^[xX*]$")


# A version rule that is not understood.
class Unread(ValueError):
    pass


# Returns: ``version`` as something to compare: its numbers (without zeros at the end), whether it is a
#   final release, and what follows them that sets it apart (rc.1, post1); None when it is no version.
def key(version: str) -> tuple | None:
    m = _VERSION.match(str(version).strip())
    if not m:
        return None
    numbers = [int(m.group(1) or 0), *(int(n) for n in m.group(2).split("."))]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    final = bool(_FINAL.match(m.group(3)))
    words = tuple((0, int(w), "") if w.isdigit() else (1, 0, w.lower())
                  for w in re.findall(r"\d+|[A-Za-z]+", m.group(3).split("+")[0]))
    return tuple(numbers), final, words


# Returns: The numbers of ``version`` with the one at ``at`` one higher and nothing after it, as a key.
def _next(numbers: list[int], at: int) -> tuple:
    return key(".".join(str(n) for n in [*numbers[:at], numbers[at] + 1]))


# Returns: The comparisons ([(operator, key)]) one term of a rule stands for: ``op`` as written ("" for
#   none) on ``text``, as ``style`` (newest) reads it.
# Errors: Unread.
def _comparisons(op: str, text: str, style: str) -> list[tuple[str, tuple]]:
    parts = text.lstrip("vV").split(".")
    fixed = parts[:next((i for i, p in enumerate(parts) if _WILD.match(p)), len(parts))]
    wild = len(fixed) < len(parts)
    if wild and not fixed:
        return []
    k = key(".".join(fixed))
    m = _VERSION.match(".".join(fixed))
    if k is None or m is None:
        raise Unread(text)
    numbers = [int(n) for n in m.group(2).split(".")]
    last = len(numbers) - 1
    op = {"===": "=", "==": "="}.get(op, op or ("^" if style == "cargo" else "="))
    if style and len(parts) < 3 and op in ("=", ">", "<="):
        # npm and Cargo read a version cut short as every release it begins.
        after = _next(numbers, last)
        return {"=": [(">=", k), ("<", after)], ">": [(">=", after)], "<=": [("<", after)]}[op]
    if wild:
        if op == "!=":
            raise Unread(text)
        if op in ("=", "~", "^", "~=", "~>"):
            return [(">=", k), ("<", _next(numbers, last if op != "^" else 0))]
    if op == "^":
        first = next((i for i, n in enumerate(numbers) if n), last)
        return [(">=", k), ("<", _next(numbers, first))]
    if op == "~":
        return [(">=", k), ("<", _next(numbers, min(last, 1)))]
    if op in ("~=", "~>"):
        return [(">=", k), ("<", _next(numbers, max(last - 1, 0)))]
    return [(op, k)]


# Returns: The newest of ``versions`` that ``rule`` allows, "" when it allows none. ``style`` is whose rules
#   they are where they differ: "cargo", "npm" or "" (Python, Ruby). A trial release counts only when the
#   rule names one, or when there is no other.
# Errors: Unread.
def newest(versions: list[str], rule: str, *, style: str = "") -> str:
    known = sorted(((k, v) for v in versions if (k := key(v)) is not None), key=lambda x: x[0])
    allowed: list[tuple[tuple, str]] = []
    trial = False
    for one in str(rule or "").split("||"):
        one = re.sub(r"(\S+)\s+-\s+(\S+)", r">=\1 <=\2", one.strip())
        terms, at = [], 0
        while at < len(one):
            m = _TERM.match(one, at)
            if m is None:
                raise Unread(rule)
            terms += _comparisons(m.group(1) or "", m.group(2), style)
            at = m.end()
        trial = trial or any(not k[1] for _op, k in terms)
        allowed += [(k, v) for k, v in known if all(_OPS[op](k, want) for op, want in terms)]
    final = [x for x in allowed if x[0][1]]
    pick = allowed if trial or not final else final
    return max(pick, key=lambda x: x[0])[1] if pick else ""


__all__ = ("Unread", "key", "newest")
