# harness/entries/key_forms.py
# Purpose: An account's key as a program's own files and variables hold it other than as it is: with the escapes of JSON,
#   a URL, XML, a shell or a settings file, and in base64, alone or among other words ("user:key", as a registry's login,
#   a Basic header and a .netrc's neighbours have it), once or twice, whose letters are others at each of its three
#   shifts. What is sent to a machine has each replaced by the same form of what stands for the key there, and is looked at
#   once more, where base64 broken over lines is found too. Not known: a key in hexadecimal digits, in base64 of UTF-16,
#   packed or encrypted. No adapter writes one so.
# Used by: harness.entries.intercept (KeyPlan), harness.entries.remote, tests/entries/test_key_forms.py.

from __future__ import annotations

import base64
import html
import json
import re
from urllib.parse import quote, quote_plus

# A key shorter than this (bytes) could be part of any word: it has no placeholder and is never taken out, only found, where
#   it stands by itself or between what sets a login apart.
SHORT = 8
# One shorter than this is found in base64 only as the end of a whole "user:key".
LEAST = 4
# The shortest lines that base64 is broken into.
LINE = 64
_RUNS = ((re.compile(rb"[A-Za-z0-9+/]{6,}={0,2}"), b"+/"), (re.compile(rb"[A-Za-z0-9_-]{6,}={0,2}"), b"-_"))
_APART = rb"[\s:;,=/@\"'\x00]"


# What writers of JSON spell by its number though they need not: Go's, Gson's, and .NET's (in capitals).
_SPELLED = (("&<>", "04x"), ("&<>='", "04x"), ("&<>'+`\"", "04X"))
# The signs a URL's writer leaves: none, a path's, JavaScript's encodeURIComponent, and Go's before its host.
_LEFT = ("", "/", "!~*'()", "$&+,;=")


# Returns: ``text`` as JSON's writers put it between quotes.
def _json(text: str) -> list[str]:
    plain = [json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]]
    for said in tuple(plain):
        for signs, digits in _SPELLED:
            now = said
            for c in signs:
                now = now.replace('\\"' if c == '"' else c, f"\\u{ord(c):{digits}}")
            plain.append(now)
    # (And YAML's, which has shorter numbers.)
    plain.append(re.sub(r"\\u00(..)", lambda m: f"\\x{m[1].upper()}", plain[0]))
    return [*plain, *(p.replace("/", "\\/") for p in plain)]


# Returns: ``text`` as writers of URLs put it there.
def _url(text: str) -> list[str]:
    made = [*(quote(text, safe=x) for x in _LEFT), quote_plus(text)]
    made += [x.replace("~", "%7E") for x in made]
    made += [re.sub("%[0-9A-F]{2}", lambda m: m[0].lower(), x) for x in made]
    return [*made, *(quote(x, safe="") for x in made[:1])]


# Returns: ``text`` in every form with escapes, in the same order for any text.
def _forms(text: str) -> list[str]:
    once = _json(text)
    return [*once, *(json.dumps(x)[1:-1] for x in once), *_url(text),
            html.escape(text, quote=False), html.escape(text), html.escape(text).replace("&#x27;", "&#39;").replace("&quot;", "&#34;"),
            html.escape(text).replace("&#x27;", "&apos;"),
            *(text.replace("'", x) for x in ("'\\''", "'\"'\"'", "''")), text.replace("%", "%%")]


# Returns: [(``key``'s form with escapes, the same form of ``by``)], for those that are not the key itself.
def escaped(key: str, by: str) -> list[tuple[bytes, bytes]]:
    out: dict[bytes, bytes] = {}
    for form, same in zip(_forms(key), _forms(by), strict=True):
        out.setdefault(form.encode(), same.encode())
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
        kept = {k: by for k, by in swaps.items() if len(k.encode()) >= SHORT}
        # (Longest first: one key may be part of another.)
        self._plain = sorted({f: (b, k) for k, by in kept.items() for f, b in escaped(k, by)}.items(), key=lambda x: -len(x[0]))
        self._whole = [(k.encode(), by.encode()) for k, by in sorted(kept.items(), key=lambda kv: -len(kv[0]))]
        # {a short key: (what finds it, what finds it with escapes, whether only as the end of a login)}.
        self._short = {k: (_apart(k.encode()), [_apart(f) for f, _ in escaped(k, "")], len(k.encode()) < LEAST)
                       for k in swaps if k and k not in kept}
        once = {x: k for k in kept for x in letters(k.encode())}
        self._letters = {y: k for x, k in once.items() for y in letters(x)} | {
            x: k for form, (_by, k) in self._plain for x in letters(form)} | once
        # (Base64 broken over lines of 64 letters or more: of two pieces that follow each other, one is whole.)
        self._halves = {x[at:at + size]: k for x, k in self._letters.items() if (size := min(len(x) // 2, LINE // 2)) >= SHORT
                        for at in (0, size)}
        # (And base64 whose signs a URL or JSON has escaped.)
        self._halves |= {y: k for x, k in self._letters.items()
                         for y in (_percent(x, b"%%%02X"), _percent(x, b"%%%02x"), x.replace(b"/", b"\\/")) if y != x}
        # What a file is looked through for before it is read here.
        self.signs = [f for f, _ in self._plain] + [x for x in self._letters if x] + list(self._halves) + [
            x for k in self._short for x in ({f for f, _ in escaped(k, "")} | (
                letters(b":" + k.encode()) if len(k.encode()) < LEAST else letters(k.encode()))) if x]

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
    def _opened(self, run: bytes, more: bytes, again: bool = True) -> bytes:
        text = run.rstrip(b"=")
        for at in range(min(4, len(text))):
            said, end = _said(text[at:], more)
            left = said
            for key, by in self._whole:
                left = left.replace(key, by)
            for form, (by, _key) in self._plain:
                left = left.replace(form, by)
            if again and any(x in left for x in self._letters):
                for inner, signs in _RUNS:
                    left = inner.sub(lambda m, signs=signs: self._opened(m[0], signs, False), left)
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
                     if len(x) >= SHORT and x in data), "") or (self._shortly(data) if self._short else "")

    # Returns: The short key that ``data`` holds in another form than as it is, or "".
    def _shortly(self, data: bytes) -> str:
        for key, (_own, forms, _end) in self._short.items():
            if any(f.search(data) for f in forms):
                return key
        for run, more in _RUNS:
            for m in run.finditer(data):
                text = m[0].rstrip(b"=")
                for at in range(4):
                    said, _ = _said(text[at:], more)
                    for key, (own, _forms, end) in self._short.items():
                        if (at == 0 and said.isascii() and said.decode().isprintable() and said.endswith(b":" + key.encode())
                                if end else own.search(said)):
                            return key
        return ""


# Returns: ``text`` with ``key`` replaced by ``by`` where it stands by itself.
def replaced(text: str, key: str, by: str) -> str:
    return _apart(key.encode("utf-8", "surrogateescape")).sub(
        lambda _m: by.encode(), text.encode("utf-8", "surrogateescape")).decode("utf-8", "surrogateescape")


# Returns: (what the base64 letters ``part``, without their end's "=", say; a last letter that says nothing).
def _said(part: bytes, more: bytes) -> tuple[bytes, bytes]:
    end = b""
    if len(part) % 4 == 1:
        part, end = part[:-1], part[-1:]
    return base64.b64decode(part + b"=" * (-len(part) % 4), altchars=more), end


# Returns: The base64 letters ``letters_`` as a URL has them, each escape written by ``form``.
def _percent(letters_: bytes, form: bytes) -> bytes:
    return letters_.replace(b"+", form % ord("+")).replace(b"/", form % ord("/"))


# Returns: What finds ``key`` where it stands by itself.
def _apart(key: bytes) -> re.Pattern:
    return re.compile(rb"(?:(?<=" + _APART + rb")|^)" + re.escape(key) + rb"(?=" + _APART + rb"|$)")
