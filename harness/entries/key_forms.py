# harness/entries/key_forms.py
# Purpose: An account's key as a program's own files and variables hold it other than as it is: with JSON's or a URL's
#   escapes, and in base64, alone or among other words ("user:key", as a registry's login, a Basic header and a
#   .netrc's neighbours have it), whose letters are others at each of its three shifts. What is sent to a machine has
#   each replaced by the same form of what stands for the key there, and is looked at once more.
# Used by: harness.entries.intercept (KeyPlan), harness.entries.remote, tests/entries/test_key_forms.py.

from __future__ import annotations

import base64
import json
import re
from urllib.parse import quote, quote_plus

# A key shorter than this (bytes) could be part of any word: it is known in base64 only where it stands alone there or
#   between what sets a login apart, and is no proof by its letters in base64 alone.
SHORT = 8
# One shorter than this is not looked for in another form at all.
LEAST = 4
_RUNS = ((re.compile(rb"[A-Za-z0-9+/]{6,}={0,2}"), b"+/"), (re.compile(rb"[A-Za-z0-9_-]{6,}={0,2}"), b"-_"))
_APART = rb"[\s:;,=/@\"'\x00]"


# Returns: [(``key``'s form with escapes, the same form of ``by``)], for those that are not the key itself.
def escaped(key: str, by: str) -> list[tuple[bytes, bytes]]:
    made = (lambda v: json.dumps(v)[1:-1], lambda v: json.dumps(v, ensure_ascii=False)[1:-1], lambda v: quote(v, safe=""),
            quote, quote_plus)
    out = {f(key).encode(): f(by).encode() for f in made}
    out.pop(key.encode(), None)
    return list(out.items())


# Returns: The letters that ``key`` always has in base64, at each shift and in both alphabets, whatever stands beside it.
def letters(key: bytes) -> set[bytes]:
    out = set()
    for shift in range(3):
        text = base64.b64encode(b"\0" * shift + key)
        out.add(text[(shift * 8 + 5) // 6:(shift + len(key)) * 8 // 6])
    return out | {x.translate(bytes.maketrans(b"+/", b"-_")) for x in out}


# The keys of ``swaps`` ({key: what stands for it, "" for nothing}), in every form.
class Forms:

    def __init__(self, swaps: dict[str, str]) -> None:
        kept = {k: by for k, by in swaps.items() if len(k.encode()) >= LEAST}
        # (Longest first: one key may be part of another.)
        self._plain = sorted({f: (b, k) for k, by in kept.items() if len(k.encode()) >= SHORT
                              for f, b in escaped(k, by)}.items(), key=lambda x: -len(x[0]))
        self._whole = [(k.encode(), by.encode(), k, None if len(k.encode()) >= SHORT else re.compile(
            rb"(?:(?<=" + _APART + rb")|^)" + re.escape(k.encode()) + rb"(?=" + _APART + rb"|$)"))
            for k, by in sorted(kept.items(), key=lambda kv: -len(kv[0]))]
        self._letters = {x: k for k in kept for x in letters(k.encode())}
        # (Base64 broken over lines: where a line ends in the key, one half of its letters is whole.)
        self._halves = {h: k for x, k in self._letters.items() if len(x) >= 2 * SHORT
                        for h in (x[:len(x) // 2], x[len(x) - len(x) // 2:])}
        # What a file is looked through for before it is read here.
        self.signs = [f for f, _ in self._plain] + [x for x in self._letters if x] + list(self._halves)

    # Returns: ``data`` without a key in any form but as it is. ``pairs`` is given (what was there, what is now).
    def without(self, data: bytes, pairs: list | None = None) -> bytes:
        def told(was: bytes, now: bytes) -> bytes:
            if pairs is not None and now != was:
                pairs.append((was, now))
            return now

        for form, (by, _key) in self._plain:
            if form in data:
                data = data.replace(form, told(form, by))
        if any(x in data for x in self._letters):
            for run, more in _RUNS:
                data = run.sub(lambda m, more=more: told(m[0], self._opened(m[0], more)), data)
        return data

    # Returns: The run of base64 letters ``run`` with the keys taken out of what it says. (What stands right before it
    #   may be letters too, a path's or a word's: it begins at any of the first four.)
    def _opened(self, run: bytes, more: bytes) -> bytes:
        text = run.rstrip(b"=")
        for at in range(min(4, len(text))):
            part = text[at:]
            end = b""
            if len(part) % 4 == 1:
                part, end = part[:-1], part[-1:]
            said = base64.b64decode(part + b"=" * (-len(part) % 4), altchars=more)
            left = said
            for key, by, _name, apart in self._whole:
                left = left.replace(key, by) if apart is None else apart.sub(lambda _m, by=by: by, left)
            for form, (by, _key) in self._plain:
                left = left.replace(form, by)
            if left != said:
                made = base64.b64encode(left, altchars=more)
                return text[:at] + (made if run != text else made.rstrip(b"=")) + end
        return run

    # Returns: The key that ``data``, which ``without`` gave, still holds in some form, or "".
    def left(self, data: bytes) -> str:
        for form, (_by, key) in self._plain:
            if form in data:
                return key
        return next((key for known in (self._letters, self._halves) for x, key in known.items()
                     if len(x) >= SHORT and x in data), "")
