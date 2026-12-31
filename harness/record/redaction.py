# harness/record/redaction.py
# Purpose: Removes secrets from what a person is shown or asked to hand over.
# Used by: harness.context.project_sources, harness.haskap_agents.activity,
#   harness.providers.search.{query_guard,refusals}, harness.runtime.credentials,
#   harness.ui.server.
# One module for every place that makes a record readable outside the run directory:
# the troubleshooting report, the raw records the page opens on request, a tool call's
# output. Beyond the secret
# scan's own patterns (harness.checks.secrets), applied to strings, it finds: a
# Z.ai key (<hex id>.<secret>), short `sk-` keys, an `hx-` grant token the egress proxy
# gives a run, Authorization, cookie and session headers (under the current and the
# earlier product name), `NAME=value` environment assignments with unquoted values, a
# `#setup=` link, URL secrets and OAuth codes, private key blocks, quoted assignments
# inside JSON strings (`password = \"...\"`), sign-in codes however a mail writes them
# (a standalone 4-8 digit group in a string about signing in, unless _keeps_digits
# judges it a count, id, port, version, date or error code), session and cookie ids,
# the stored owner password hash (`scrypt$...`), any value under a key that says it is a
# secret (secret_key), and every secret this process holds, removed by exact value.
# Redactor.value walks the structure and replaces text inside strings, so the result
# has the same shape as the input: nothing is serialized and re-parsed, so a match cannot
# break the document and a damaged record cannot stop a report.
# The rules themselves are in Rust (harness/platform/shared/native/src/record/redaction.rs).
# Limits: text that matches none of these (a password written in prose, a secret in the
# project's code that matches no pattern) is not found. Reports name how many values
# each rule removed, so the claim is checkable. Standard library only at import; the
# secret stores are read lazily, only to learn values to remove.

from __future__ import annotations

import base64
import contextlib
import html
import json
import re
import urllib.parse
from collections.abc import Callable, Iterable

from harness.platform import native

_native = native.part("redaction")
# Values this short are not worth (and would be unsafe) to replace by exact
# match: "abc" is everywhere.
MIN_KNOWN = 8

# Replaces secrets in text and in nested records: Redactor(known) with the exact secret values
#   to remove (shorter than MIN_KNOWN are ignored); with sign_in_lines=True digit groups count as
#   sign-in codes only on a line about signing in. text(s), value(obj) (names decide too) and
#   free_text(obj) (they do not) give what was passed without its secrets; `counts` maps each
#   rule's name to how many values it replaced (never the values), summary() says the same.
Redactor = _native.Redactor

# secret_key(key) -> whether a key name says its value is a secret (api_key, password, token, ...),
#   compared lowercase with "-" and spaces as "_", and not a digest, id or token count.
secret_key = _native.secret_key


# Collects every secret value this process can name, to be removed by exact match: the
#   secrets harness.runtime.credentials holds and has withdrawn, credential environment
#   variables, keys saved from the connections page (harness.runtime.provider_keys), the
#   mail account's sign-in credential (harness.access.config), the connected GitHub
#   token (harness.github.auth), and `extra` (the owner session a report is made for).
# Returns: The values of at least MIN_KNOWN characters, longest first. A store that
#   cannot be read contributes nothing (any exception is suppressed), so a report is never
#   refused for it. Callers use the values only to build a Redactor.
def known_secrets(extra: Iterable[str] = ()) -> tuple[str, ...]:
    import os

    found: set[str] = {v for v in extra if isinstance(v, str)}
    with contextlib.suppress(Exception):
        from harness.runtime import credentials

        found.update(v for v in credentials.snapshot().values() if isinstance(v, str))
        found.update(credentials.withdrawn_values())
        found.update(os.environ.get(name) or "" for name in credentials.credential_names())
    with contextlib.suppress(Exception):
        from harness.runtime import provider_keys

        # The key file read once for every provider (saved_key each would read it again).
        saved = provider_keys.saved_keys()
        found.update(v for v in (saved.get(p.env) for p in provider_keys.PROVIDERS.values()) if v)
    with contextlib.suppress(Exception):
        # The person's keys for runs (harness.runtime.run_keys).
        from harness.runtime import run_keys

        found.update((*run_keys.all_values(), *run_keys.withdrawn_values()))
    with contextlib.suppress(Exception):
        # The mail account's credential for sign-in codes (harness.access.config).
        from harness.access import config as access_config

        found.add(access_config.smtp_password())
    with contextlib.suppress(Exception):
        from harness.github import auth

        token, _where = auth.load_token()
        if token:
            found.add(token)
    return tuple(sorted((v for v in found if len(v) >= MIN_KNOWN), key=len, reverse=True))


# What a known value is replaced by (hiding).
KNOWN = "[redacted secret]"


# The least of a value that is known where a line begins or ends (hiding's ``ends``), and, when it is but the start of an
#   ordinary word, how long that must be ("custom" is no piece of a key "customer").
LEAST_PIECE, LEAST_WORD = 6, 12
# How much of a value is known anywhere in a text: this many characters after the last sign among the first PREFIX of them,
#   which a service puts before all its keys (sk-ant-api03-), but no more than MOST of the value (and LEAST_WORD).
PREFIX, AFTER, MOST = 16, 8, 0.6
# What a service puts before all its keys (sk-ant-api03-, ghp_), and how many characters after it say that a line ends with one.
_SERVICE, SAID = re.compile(r"(?:[a-z][a-z0-9]{1,7}[-_]){1,3}"), 4
# A plain mail address: many people's differ in their first letters alone, so it is known only as a whole.
MAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# An address without its scheme: a name, its password (the group) and the host.
_SIGNED_IN = re.compile(r"[^\s:/@]+:(\S+)@[\w-]+(?:\.[\w-]+)*(?::\d+)?(?:/\S*)?")
# A word of a name (project, MyProject, app2024, 2024): none has more than 20 letters in a row.
_NAMING = re.compile(r"(?:[A-Z][a-z]{2,19})+\d{0,4}|[a-z]{1,20}\d{0,4}|[A-Z]{1,20}\d{0,4}|\d{1,8}")
# What an address calls a part of it that is a secret (?api_key=, &sig=).
_SECRETS_NAME = re.compile(r"(?i).*(?:key|token|secret|password|passwd|pass|pwd|sig|signature|auth|credentials?|sas|code|key[-_]?id)")
# A private key as a file holds it, and how the lines of every such key begin: the same words for all of its kind.
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(.*?)(?:-----END|$)", re.DOTALL)
_KEY_BEGINS = re.compile(r"MI[IGH]|M[CF][0-9A-Za-z+/]CAQ|MHcCAQ|MHQCAQ|b3BlbnNzaC1r")
# How much of a value is read as JSON, how far in, and how many of its fields.
JSON_CHARS, JSON_DEPTH, JSON_FIELDS = 65536, 8, 2000
# One setting of a line of them (Server=db;Password=x, host=db password=x).
_PAIR = re.compile(r"(?:^|[;\s])([A-Za-z][\w ]{0,40}?) ?= ?([^;\s]+)")
# A sign-in as curl and browsers write it: the name and the password together, in base64.
_BASIC = re.compile(r"(?i)(\bbasic\s+)([A-Za-z0-9+/_-]{8,}={0,2})")


# Returns: Value ``v`` in the ways a file or a program writes it: as it is, in a .env, in JSON (also JSON within JSON), in an
#   address, on a web page.
def _written(v: str) -> set[str]:
    out = {v, v.replace("\\", "\\\\").replace('"', '\\"'), html.escape(v)}
    for plain in (True, False):
        once = json.dumps(v, ensure_ascii=plain)[1:-1]
        out |= {once, once.replace("/", "\\/"), json.dumps(once, ensure_ascii=plain)[1:-1]}
    for safe in ("", "/"):
        said = urllib.parse.quote(v, safe=safe)
        out |= {said, re.sub("%[0-9A-F]{2}", lambda m: m[0].lower(), said)}
    return out


# Returns: What takes every value known_secrets names now out of a text that goes to a model or a teammate, in each way
#   _written knows and in a Basic sign-in, and changes nothing else: what only looks like a secret stays, so a reviewer
#   reads the code as it is, and a patch keeps its lines. The larger part of a value goes too (_head), since something may
#   have cut the text; a text is still cleaned before Haskap cuts it. With ``ends``, for words that were cut before (a
#   program's last ones, a page of a file), what a line begins or ends with goes as well where it is the rest or the start of
#   a value (LEAST_PIECE characters of it or more).
#   (A person's key for runs is never too short to be known: harness.runtime.run_keys.LEAST_CHARS is MIN_KNOWN.)
def hiding(*, ends: bool = False) -> Callable[[str], str]:
    values = known_secrets()
    if not values:
        return lambda text: text
    pieces, weak = [], set()
    for v in values:
        for piece, before, after in _secrets_of(v):
            for p in dict.fromkeys((piece, urllib.parse.unquote(piece))):
                if not before + after or _worth(p):
                    pieces.append(p)
                elif p:
                    weak.add((before, p, after))
    known = {w for v in (*values, *pieces) for w in _written(v)}
    find = re.compile("|".join(re.escape(v) for v in sorted(known, key=lambda v: (-len(v), v))))
    signed = []
    for before, p, after in weak:
        any_way = "|".join(re.escape(w) for w in sorted(_written(p), key=len, reverse=True))
        signed.append((before, after, re.compile(f"{re.escape(before)}(?:{any_way})" + (re.escape(after) or r"(?!\w)"))))
    parts = [(v, _head(v), _head(v[::-1])) for v in pieces]

    def sign_in(m: re.Match) -> str:
        try:
            said = base64.b64decode(m[2].rstrip("=") + "=" * (-len(m[2].rstrip("=")) % 4), altchars=None if
                                    not set(m[2]) & {"-", "_"} else b"-_").decode("utf-8", "replace")
        except ValueError:
            return m[0]
        # (A password too ordinary to be known by itself is one after a name, as in its address.)
        known_there = any(v in said for v in (*values, *pieces)) or (":", said.partition(":")[2], "@") in weak
        return m[1] + KNOWN if known_there else m[0]

    def hide(text: str) -> str:
        if not text:
            return text
        was = text
        text = _BASIC.sub(sign_in, find.sub(KNOWN, text))
        for before, after, it in signed:
            if before in text:
                text = it.sub(before + KNOWN + after, text)
        for v, first, last in parts:
            if v[:first] in text or v[-last:] in text:
                text = _without_parts(text, v, first, last)
        if ends:
            text = "\n".join(_without_pieces(line, pieces) for line in text.split("\n"))
        if text != was:
            if len(_TOLD) > 5000:
                _TOLD.clear()
            _TOLD.update(_around(text))
        return text

    return hide


# What stood around each mark that hiding put in the place of a value, in this process: a text may also hold the same words
#   because it is about them.
_TOLD: set[tuple[str, str]] = set()


# Returns: The few characters before and after each mark in ``text``, on its line.
def _around(text: str) -> set[tuple[str, str]]:
    out, at = set(), text.find(KNOWN)
    while at >= 0:
        end = at + len(KNOWN)
        out.add((text[max(0, at - 6):at].rpartition("\n")[2], text[end:end + 6].partition("\n")[0]))
        at = text.find(KNOWN, end)
    return out


# Returns: Whether a mark in ``text`` stands in the place of a value, as far as this process put it there.
def stands_for_a_value(text: str) -> bool:
    # (The line may have been put behind other words since, or before them.)
    return KNOWN in text and any(there == told or len(told[0]) + len(told[1]) > 3 and there[0].endswith(told[0])
                                 and there[1].startswith(told[1]) for there in _around(text) for told in tuple(_TOLD))


# Returns: The parts of value ``v`` that are the secret, each with the signs it is known between where it is too ordinary to be
#   known by itself ("letmein" in ":letmein@"): all of ``v`` with none, but of an address its password, its name to sign in
#   with, what it calls a key or a token, and each part of its path that is made of no words. Nothing for one that is known
#   only as a whole (a mail address, an address without any). Of a line of settings (AccountName=a;AccountKey=x) it is what
#   is called a key or a password there.
#   Of a JSON object it is the same, by the names of its fields; of a private key, each line of it.
def _secrets_of(v: str) -> list[tuple[str, str, str]]:
    if MAIL.fullmatch(v):
        return []
    within = _of_json(v) or [(line, "", "") for line in _key_lines(v)]
    if within:
        return within
    pairs = _PAIR.findall(v) if _PAIR.match(v) else []
    named = [s for name, value in pairs if _SECRETS_NAME.fullmatch(name) and (s := _said_secret(name, value.strip("'\"")))]
    if len(pairs) > 1 and named:
        return named
    _scheme, sep, rest = v.partition("://")
    if not sep:
        # (An address without its scheme: name:password@host. Any other "@" is one of the value's own signs.)
        plain = _SIGNED_IN.fullmatch(v)
        return [(v, "", "")] if plain is None else [(plain[1], ":", "@")]
    host = re.split(r"[/?#]", rest, maxsplit=1)[0]
    # (A password with a "/" in it as it is ends the host too early.)
    who, at, _after = (rest if "@" not in host and re.search(r":\D", host) else host).rpartition("@")
    rest, out = rest[len(who) + len(at):] if at else rest, []
    if at:
        name, colon, password = who.partition(":")
        if password:
            out.append((password, ":", "@"))
        if _odd(name) and (not password or len(name) >= PREFIX) or not colon and _worth(name):
            out.append((name, "", ""))
    places = []
    for part in re.split(r"[/?&#;]", rest)[1:]:
        name, equals, value = part.partition("=")
        if equals and _SECRETS_NAME.fullmatch(name):
            out += filter(None, [_said_secret(name, value)])
        else:
            places.append(value if equals else part)
    odd = [p for p in places if _odd(p)]
    if not odd and not out:
        odd = sorted((p for p in places if _worth(p) and not _named(p)), key=len)[-1:]
    return out + [(p, "", "") for p in odd]


# Returns: What _secrets_of says of JSON object ``v`` (a cloud's key file); [] for what is none, or names no secret.
def _of_json(v: str) -> list[tuple[str, str, str]]:
    if not v.lstrip().startswith("{") or len(v) > JSON_CHARS:
        return []
    try:
        todo = [(json.loads(v), "", 0)]
    except (ValueError, RecursionError):
        return []
    out, seen = [], 0
    while todo and seen < JSON_FIELDS:
        (it, name, deep), seen = todo.pop(), seen + 1
        if isinstance(it, (dict, list)) and deep < JSON_DEPTH:
            todo += [(x, str(k), deep + 1) for k, x in it.items()] if isinstance(it, dict) else [(x, name, deep + 1) for x in it]
        elif isinstance(it, str):
            lines = _key_lines(it)
            if lines:
                out += [(line, "", "") for line in lines]
            elif not _SECRETS_NAME.fullmatch(name):
                # (An address stays, but not the password in it.)
                out += [s for s in _secrets_of(it) if s[1] == ":"] if "://" in it else []
            elif (said := _said_secret(name, it)) and said[1]:
                out += [(it, f'"{name}":{space}"', '"') for space in ("", " ")]
            elif said:
                out.append(said)
    return out


# Returns: The lines of the private key in ``v`` (its line ends as they are, written \n, or lost when it was pasted as one
#   line: a file has 64 characters in each, OpenSSH's 70); [] for what holds none.
def _key_lines(v: str) -> list[str]:
    out = []
    for body in _PEM.findall(v):
        for line in re.findall(r"[A-Za-z0-9+/=_-]{8,}", re.sub(r"\\+[nr]", "\n", body)):
            out += [line] if len(line) <= 80 else [line[i:i + n] for n in (64, 70) for i in range(0, len(line), n)]
    return [line for line in out if len(line) >= MIN_KNOWN]


# Returns: ``value``, which an address or a list of settings calls ``name``, a secret's, as _secrets_of says it; None for one
#   of a few characters. (Letters alone may be a secret there: a long one is known by itself, as a whole.)
def _said_secret(name: str, value: str) -> tuple[str, str, str] | None:
    if len(value) >= LEAST_WORD or _worth(value):
        return value, "", ""
    return (value, f"{name}=", "") if len(value) >= SAID else None


# Returns: Whether part ``s`` of an address is words, or words and numbers, joined as in a name (my-project, app_2024).
def _named(s: str) -> bool:
    words = re.split(r"[-_.+~ ]+", s)
    return len(words) > 1 and all(not w or _NAMING.fullmatch(w) for w in words)


# Returns: Whether part ``s`` of an address is made of no words: letters and digits mixed, or letters no word has.
def _odd(s: str) -> bool:
    odd = [w for w in re.split(r"[-_.+~ ]+", urllib.parse.unquote(s)) if w and not _NAMING.fullmatch(w)]
    return len(s) >= MIN_KNOWN and (len(odd) > 1 or any(len(w) >= LEAST_PIECE for w in odd))


# Returns: Part ``s`` of an address if it is long and odd enough to be known by itself, else "".
def _worth(s: str) -> str:
    return s if len(s) >= MIN_KNOWN and not _plain(s) else ""


# Returns: How many of the first characters of ``v`` say that it is this value and no other of its kind.
def _head(v: str) -> int:
    if _KEY_BEGINS.match(v):
        return len(v)
    signs = [i + 1 for i, c in enumerate(v[:PREFIX]) if not c.isalnum()]
    n = min(max(signs, default=0) + AFTER, max(LEAST_WORD, round(len(v) * MOST)), len(v))
    while n < len(v) and _plain(v[:n]):
        n += 1
    return n


# Returns: Whether ``piece`` is ordinary words alone.
def _plain(piece: str) -> bool:
    return all(w.isalpha() and (w.islower() or w.isupper() or w.istitle()) for w in piece.split())


# Returns: ``text`` without each start of ``v`` of ``first`` characters or more, and each end of it of ``last`` or more.
def _without_parts(text: str, v: str, first: int, last: int) -> str:
    out, at = [], 0
    while (i := text.find(v[:first], at)) >= 0:
        n = first
        while n < len(v) and text[i + n:i + n + 1] == v[n]:
            n += 1
        out += [text[at:i], KNOWN]
        at = i + n
    text, out, at = "".join([*out, text[at:]]), [], 0
    while (i := text.find(v[-last:], at)) >= 0:
        n = last
        while n < len(v) and i + last - n > at and text[i + last - n - 1] == v[-n - 1]:
            n += 1
        out += [text[at:i + last - n], KNOWN]
        at = i + last
    return "".join([*out, text[at:]])


# Returns: Whether ``piece`` of a value may be told from an ordinary word, and (``first``: a start of it) from the start of
#   every key of its service.
def _telling(piece: str, first: bool = False) -> bool:
    if first and _KEY_BEGINS.match(piece) and len(piece) < 48:
        return False
    before = _SERVICE.match(piece) if first else None
    return len(piece) >= (before.end() + SAID if before else LEAST_PIECE) and (len(piece.strip()) >= LEAST_WORD or not _plain(piece))


# Returns: ``line`` without the end of one of ``values`` that it begins with, or the start of one that it ends with.
def _without_pieces(line: str, values: list[str]) -> str:
    n = LEAST_PIECE
    body = line.rstrip(" .\u2026\r")
    if len(body) < n:
        return line
    for v in values:
        at = v.find(body[:n], 1)
        while at > 0:
            if body.startswith(v[at:]) and _telling(v[at:]):
                line = KNOWN + line[len(v) - at:]
                break
            at = v.find(body[:n], at + 1)
        body = line.rstrip(" .\u2026\r")
        at = v.find(body[-n:]) if len(body) >= n else -1
        while at >= 0:
            if body.endswith(v[:at + n]) and _telling(v[:at + n], True):
                line = body[:len(body) - at - n] + KNOWN + line[len(body):]
                break
            at = v.find(body[-n:], at + 1)
        body = line.rstrip(" .\u2026\r")
    return line


# The parts of a record that say where a thing is or which one, by which it is found again. They stay: a key in one of them
#   goes where a text for a model is made of it.
AS_IT_IS = frozenset({"event", "signal", "path", "sha256", "outputs", "kind", "status", "state", "node", "commit", "model",
                      "connection", "provider", "entry_point", "id", "cid", "rid", "sid", "mid", "nid", "oid", "uid", "pid"})


# Returns: ``row`` (a record's strings, lists and dicts) with ``hide`` (hiding) done to every text in it but those.
def hidden_in(row, hide: Callable[[str], str]):
    if isinstance(row, str):
        return hide(row)
    if isinstance(row, dict):
        return {k: v if k in AS_IT_IS or str(k).endswith("_id") else hidden_in(v, hide) for k, v in row.items()}
    if isinstance(row, (list, tuple)):
        return type(row)([hidden_in(v, hide) for v in row])
    return row


# Returns: `text` with secret-shaped strings and any `known` secret replaced.
def redact(text: str, *, known: Iterable[str] = ()) -> str:
    return Redactor(known).text(text)
