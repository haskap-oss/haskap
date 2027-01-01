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
import bisect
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
#   sign-in codes only on a line about signing in, with codes=False never. text(s), value(obj) (names decide too) and
#   free_text(obj) (they do not) give what was passed without its secrets; `counts` maps each
#   rule's name to how many values it replaced (never the values), summary() says the same.
Redactor = _native.Redactor

# secret_key(key) -> whether a key name says its value is a secret (api_key, password, token, ...),
#   compared lowercase with "-" and spaces as "_", and not a digest, id or token count.
secret_key = _native.secret_key

# without_keys(text) -> text without any private key or part of one (its first or last lines may have been cut off), for
#   whoever goes over a text line by line afterwards: of a key's lines only the first and the last say what they are.
without_keys = _native.without_keys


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
# What stands wherever a secret was taken out, by its value or its shape.
_MARK = re.compile(r"\[redacted [a-z0-9_ ]+\]")


# Returns: Whether a secret was taken out of any of ``texts``, as the marks there say.
def taken_out(*texts: str) -> bool:
    return any(_MARK.search(t) for t in texts if "[redacted " in t)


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
# How the place of a file begins, and one that is surely no key which begins with a "/" by chance: in a folder that computers have.
_PLACE = re.compile(r"(?:~|\.{1,2}|[A-Za-z]:)?[\\/]")
_FOLDERS = re.compile(_PLACE.pattern + r"""(?:home|Users|root|etc|var|opt|usr|mnt|media|srv|tmp|run|private|Volumes|Library|workspaces?
    |app|data|secrets|keys|certs|config|\.(?:aws|azure|cache|config|docker|gcloud|kube|local|secrets|ssh))[\\/]""", re.VERBOSE)
# The parts of a name in code (getUserById: get, User, By, Id; x509, oauth2callback), and which of one or two letters, or of
#   capitals alone beside others, are words there.
_PARTS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_WORDS = """
    a ai an as at be by ca cd ci cn db de do e en es eu fr gb go h id if in io ip is it js k kb ki mb md me ml ms my nl no
    of ok on or os p pk pr py qa qr s sk so st t to ts tx tz ui uk up us ux v vm we ws x abc always argv aws btn cfg chk
    cjs cmd cpu css csv ctx cwd dns fmt ftp gcp git gpu hmac html http https iam img jpeg jpg json jwt localhost lts mfa
    mjs mkdir msg mysql nginx npm oidc pdf php pkg png proxy pwd ram rpc sdk sha sms smtp sql src ssh ssl sso stmt svg tcp
    tls tmp tsv tsx txt udp uid uri url usb utc utf uuid vpc vpn www xml yaml yml zip"""
_SHORT = frozenset(_WORDS.split())
# Which letters follow each in a word ("qu", but no other after q): in a row of letters by chance some other pair soon stands.
_ROWS = """
    aabcdefghijklmnopqrstuvwxyz babcdehijlmnoprstuy cacehiklmnopqrstuvy dabcdefghijlmnoprstuvwxy
    eabcdefghijklmnopqrstuvwxyz fadefilmnoprstuy gabeghilmnoprstuwy habcdefhilmnoprstuwy iabcdefghiklmnopqrstuvwxz jaeiosu
    kabdefghiklmnoprstuwy labcdefghiklmnoprstuvwy mabcdefilmnoprstuwy nabcdefghijklmnopqrstuvwxyz
    oabcdefghijklmnopqrstuvwxyz pabcdefghiklmnoprstuwy qu rabcdefghijklmnopqrstuvwy sabcdefghiklmnopqrstuvwy
    tabcdefghilmnoprstuvwxyz uabcdefgiklmnoprstvxz vaceimouy wabcdefhiklmnoprstu xacefhioptuvy yabcdefghilmnoprstuwz
    zaeiloyz"""
_PAIRS = frozenset(row[0] + after for row in _ROWS.split() for after in row[1:])
# What an address calls a part of it that is a secret (?api_key=, &sig=).
_SECRETS_NAME = re.compile(r"(?i).*(?:key|token|secret|password|passwd|pass|pwd|sig|signature|auth|credentials?|sas|code|key[-_]?id)")
# A private key as a file holds it, and how the lines of every such key begin: the same words for all of its kind.
_PEM = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----(.*?)(?:-----END|$)", re.DOTALL)
_KEY_BEGINS = re.compile(r"MI[IGH]|M[CF][0-9A-Za-z+/]CAQ|MHcCAQ|MHQCAQ|b3BlbnNzaC1r")
# How much of a value is read as JSON, how far in, and how many of its fields.
JSON_CHARS, JSON_DEPTH, JSON_FIELDS = 65536, 8, 2000
# What a name of a password ends with, whatever is before it (PGPASSWORD, db.passwd, Pwd).
_PASSWORD = re.compile(r"(?i).*(?:password|passwd|pass|pwd)")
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
def hiding(*, ends: bool = False, values: tuple[str, ...] | None = None) -> Callable[[str], str]:
    values = known_secrets() if values is None else values
    if not values:
        return lambda text: text
    pieces, weak = [], set()
    for v in values:
        for piece, behind in _secrets_of(v):
            for p in dict.fromkeys((piece, urllib.parse.unquote(piece))):
                if not behind or behind == "@" and _worth(p):
                    pieces.append(p)
                elif p:
                    weak.add((p, behind))
    known = sorted({w for v in (*values, *pieces) for w in _written(v)}, key=lambda v: (-len(v), v))
    pieces = list(dict.fromkeys(pieces))
    # (What a line can begin or end with to be looked at for a piece of a value: any few characters of one.)
    grams = {v[i:i + LEAST_PIECE] for v in pieces for i in range(len(v) - LEAST_PIECE + 1)} if ends else set()
    placed = [(_written(p), place) for p, behind in sorted(weak) for place in _places(p, behind)]
    parts = [(v, _head(v), _head(v[::-1])) for v in pieces]

    def sign_in(m: re.Match) -> str:
        try:
            said = base64.b64decode(m[2].rstrip("=") + "=" * (-len(m[2].rstrip("=")) % 4), altchars=None if
                                    not set(m[2]) & {"-", "_"} else b"-_").decode("utf-8", "replace")
        except ValueError:
            return m[0]
        # (A password too ordinary to be known by itself is one after a name, as in its address.)
        password = said.partition(":")[2]
        known_there = any(v in said for v in (*values, *pieces)) or any(p == password for p, _behind in weak)
        return m[1] + KNOWN if known_there else m[0]

    def hide(text: str) -> str:
        if not text:
            return text
        was = text
        # (Looking for each is quicker than looking for any of them, by far in a long text.)
        there = [w for w in known if w in text]
        text = _BASIC.sub(sign_in, re.sub("|".join(map(re.escape, there)), KNOWN, text) if there else text)
        for ways, place in placed:
            if any(w in text for w in ways):
                text = place.sub(rf"\g<1>{KNOWN}", text)
        for v, first, last in parts:
            if v[:first] in text or v[-last:] in text:
                text = _without_parts(text, v, first, last)
        if ends:
            text = "\n".join(_without_pieces(line, pieces, grams) for line in text.split("\n"))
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


# Returns: The parts of value ``v`` that are the secret, each with where alone it is known when it is too ordinary to be known
#   by itself (_places; "": everywhere): all of ``v``, but of an address its password, its name to sign in with and what it
#   calls a key or a token; of one that has none, each part of its path that is made of no words, as is a long one of any.
#   Nothing for one that is known only as a whole (a mail address, an address without any, the place of a key file: what it
#   begins with is the folder of much else). Of a line of settings
#   (AccountName=a;AccountKey=x) it is what is called a key or a password there.
#   Of a JSON object it is the same, by the names of its fields; of a private key, each line of it.
def _secrets_of(v: str) -> list[tuple[str, str]]:
    if MAIL.fullmatch(v) or _is_place(v):
        return []
    within = _of_json(v) or [(line, "") for line in _key_lines(v)]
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
        return [(v, "")] if plain is None else [(plain[1], "@")]
    host = re.split(r"[/?#]", rest, maxsplit=1)[0]
    # (A password with a "/" in it as it is ends the host too early.)
    who, at, _after = (rest if "@" not in host and re.search(r":\D", host) else host).rpartition("@")
    rest, out = rest[len(who) + len(at):] if at else rest, []
    if at:
        name, _colon, password = who.partition(":")
        if password:
            out.append((password, "@"))
        if _odd(name) and (not password or len(name) >= PREFIX):
            out.append((name, ""))
    places = []
    for part in re.split(r"[/?&#;]", rest)[1:]:
        name, equals, value = part.partition("=")
        if equals and _SECRETS_NAME.fullmatch(name):
            out += filter(None, [_said_secret(name, value)])
        else:
            places.append(value if equals else part)
    return out + [(p, "") for p in places if _odd(p) and (not out or len(p) >= PREFIX)]


# Returns: Whether ``v`` is the place of a file on a computer (/home/maria/keys/account.json), not a key with a "/" in it: it is
#   in a folder that computers have, or made of words alone.
def _is_place(v: str) -> bool:
    if not _PLACE.match(v) or len(re.findall(r"[\\/]", v)) < 2 or re.search(r"[\n?=&;]", v):
        return False
    return bool(_FOLDERS.match(v)) or all(_word(w) for w in re.split(r"[\\/:_.+~ -]+", v) if w)


# Returns: What _secrets_of says of JSON object ``v`` (a cloud's key file); [] for what is none, or names no secret.
def _of_json(v: str) -> list[tuple[str, str]]:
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
                out += [(line, "") for line in lines]
            elif not _SECRETS_NAME.fullmatch(name):
                # (An address stays, but not the password in it.)
                out += [s for s in _secrets_of(it) if s[1] == "@"] if "://" in it else []
            else:
                out += filter(None, [_said_secret(name, it)])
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
#   of a few characters. (Letters alone may be a secret there: a long one is known by itself, but a name only behind its own.)
def _said_secret(name: str, value: str) -> tuple[str, str] | None:
    if _odd(value):
        return value, ""
    return (value, name) if len(value) >= SAID else None


# Returns: The places in a text where secret ``p``, too ordinary to be known by itself, is known: what is before it is the
#   first group. ``behind``: "@" for the password of an address, which stands between ":" and "@", or what it is called:
#   that name before a "=" or ":", with any capitals, and any name of a password for a password.
def _places(p: str, behind: str) -> list[re.Pattern]:
    it = "(?:" + "|".join(re.escape(w) for w in sorted(_written(p), key=len, reverse=True)) + ")"
    out = [re.compile(f"(:){it}(?=@)")] if behind == "@" else []
    name = "(?:password|passwd|pass|pwd)" if behind == "@" or _PASSWORD.fullmatch(behind) else (
        "(?<![A-Za-z0-9])" + "[-_ ]?".join(map(re.escape, re.split(r"[-_ ]+", behind))))
    return [*out, re.compile(rf"""((?i:{name})[\\"']*[ \t]*[=:][ \t]*[\\"']*){it}(?!\w)""")]


# Returns: Whether ``w``, letters and digits alone, reads as a name in code: words, each begun with a capital or the first of
#   them, with a few numbers. (Of a key that came by chance hardly one does: its capitals stand anywhere.)
def _word(w: str) -> bool:
    if not w.isascii():
        return w.isalpha()
    parts = _PARTS.findall(w)
    if "".join(parts) != w:
        return False
    if w.isdigit():
        return len(w) <= 8
    numbers = [x for x in parts if x.isdigit()]
    words = [x for x in parts if not x.isdigit()]
    # (Ten signs or more of a to f and numbers are no word but a number.)
    if len(numbers) > 2 or any(len(x) > 4 for x in numbers) or numbers and re.fullmatch(r"[0-9a-f]{10,}", w):
        return False
    for x in words:
        small = x.lower()
        if small in _SHORT:
            continue
        # (Capitals alone are a word by themselves: STAGING, TENANT2.)
        if not 2 < len(x) <= 20 or len(words) > 1 and x.isupper() or any(small[i:i + 2] not in _PAIRS for i in range(len(x) - 1)):
            return False
    return True


# Returns: Whether part ``s`` of an address is more than words, or words and numbers, joined as a name is (my-project, app_2024,
#   getUserById): letters and digits mixed, or letters no word has.
def _odd(s: str) -> bool:
    odd = [w for w in re.split(r"[-_.+~ ]+", urllib.parse.unquote(s)) if w and not _word(w)]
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
    # (Once it is no ordinary words any more, no further character makes it so again.)
    return n if n == len(v) or not _plain(v[:n]) else bisect.bisect_left(range(len(v)), True, n, key=lambda i: not _plain(v[:i]))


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
#   ``grams``: every LEAST_PIECE characters of them.
def _without_pieces(line: str, values: list[str], grams: set[str]) -> str:
    n = LEAST_PIECE
    body = line.rstrip(" .\u2026\r")
    if body[:n] not in grams and body[-n:] not in grams:
        return line
    for v in values:
        # (No longer piece than the line is.)
        at = v.find(body[:n], max(1, len(v) - len(body)))
        while at > 0:
            if body.startswith(v[at:]) and _telling(v[at:]):
                line = KNOWN + line[len(v) - at:]
                break
            at = v.find(body[:n], at + 1)
        body = line.rstrip(" .\u2026\r")
        at = v.find(body[-n:]) if len(body) >= n else -1
        while 0 <= at <= len(body) - n:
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


# Returns: What takes out of a text, or a record of them, what looks like a secret and every one Haskap holds, in each way hiding
#   knows: for what goes to someone else (a teammate, a pull request, a file that is passed on), and for what is
#   kept or found of earlier talk (a summary, the memory search). Not for what the same conversation tells its model: a key the
#   person gave it is there to be used until that part is folded into the summary. Sign-in codes stay: one is worth nothing after a few minutes, and what may be one in a task
#   about signing in (4 to 8 digits) is nearly always part of the work (a width, a number of users, a test account).
#   For many texts make it once: it reads every place a secret is kept.
def cleaning() -> Callable:
    values = known_secrets()
    hide, shapes = hiding(values=values), Redactor(values, codes=False)

    # (Also a piece of one in what says where a thing is or which one (AS_IT_IS), and in a name: a whole one goes there too.)
    def hidden(row):
        if isinstance(row, str):
            return hide(row) if len(row) >= MIN_KNOWN else row
        if isinstance(row, dict):
            return {hidden(k): hidden(v) for k, v in row.items()}
        if isinstance(row, (list, tuple)):
            return type(row)([hidden(v) for v in row])
        return row

    return lambda obj: shapes.free_text(hidden(obj))


# Returns: ``obj`` cleaned so, once.
def for_others(obj):
    return cleaning()(obj)
