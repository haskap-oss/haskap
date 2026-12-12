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
# Limits: text that matches none of these (a password written in prose, a secret in the
# project's code that matches no pattern) is not found. Reports name how many values
# each rule removed, so the claim is checkable. Standard library only at import; the
# secret stores are read lazily, only to learn values to remove.

from __future__ import annotations

import contextlib
import re
from collections import Counter
from collections.abc import Callable, Iterable
from typing import Any

from harness.runtime.legacy_names import LEGACY as _LEGACY

# Values this short are not worth (and would be unsafe) to replace by exact
# match: "abc" is everywhere.
MIN_KNOWN = 8
_PLACEHOLDER = re.compile(r"^\[redacted[^\]]*\]$")
# What follows a credential's name when it is merely being talked about.
_NOT_A_VALUE = frozenset({
    "none", "null", "nil", "true", "false", "unset", "missing", "absent", "present", "empty",
    "set", "required", "invalid", "expired", "rejected", "refused", "denied", "removed",
    "redacted", "hidden", "masked", "yes", "no", "ok", "error", "failed", "undefined"})

# The product's own session names, under its name and its earlier one (records
# written before the rename still carry those).
_APP = "(?:haskap|" + _LEGACY + ")"
_APP_UP = _APP.upper()

_NAME = (r"(?:(?:[A-Z][A-Z0-9]*_)*(?:API_?KEY|APIKEY|ACCESS_?KEY|SECRET_?KEY|SIGNING_?KEY|PRIVATE_?KEY|"
         r"SECRET|TOKEN|PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|COOKIE|AUTH|" + _APP_UP + r"_SESSION|"
         r"SESSION_(?:ID|TOKEN|KEY|COOKIE|SECRET))|(?:[A-Z][A-Z0-9]*_)+KEY)"
         r"(?:_[A-Z0-9]+)*")
# A value after ``NAME=`` or ``NAME: ``: quoted, or up to whitespace/quote/separator.
_VALUE = (r"""(?:(?P<ph>\[redacted[^\]\n]*\])|"(?P<dq>[^"\n]{4,})"|'(?P<sq>[^'\n]{4,})'|"""
          r"""(?P<bare>[^\s"',;&<>]{6,}))""")


# Returns: True when what follows a credential's name is a placeholder or an answer
#   ("missing", "[redacted]", "$VAR", "<...>", masks, fewer than 6 characters), not a credential.
def _benign(val: str) -> bool:
    v = val.strip().strip("\"'")
    return (v.lower() in _NOT_A_VALUE or bool(_PLACEHOLDER.match(v)) or v.startswith(("$", "<", "{", "%"))
            or set(v) <= {"*", "x", "X", ".", "-"} or len(v) < 6)


# A session or cookie id written as ``session=...``, ``sid: "..."``,
# ``session_id=...``: it goes whoever owns it. (The owner session a report is
# being made for is also removed by value wherever it appears.)
_SESSION_ASSIGN = re.compile(
    r"""(?i)(?<![A-Za-z0-9])(?P<name>\\?["']?(?:""" + _APP + r"""[_-]?session|php_?sess_?id|jsession_?id|"""
    r"""sess(?:ion)?[_-]?(?:id|token|key|cookie|secret)|session|sid)\\?["']?)"""
    r"""(?P<sep>\s*[=:]\s*)(?P<q>\\?["']?)(?P<val>[A-Za-z0-9_\-.~+/]{8,})""")
# ``owner session <48 hex>``: the word "session" and a long id, nothing between.
_SESSION_BARE = re.compile(
    r"""(?i)\b(?P<name>""" + _APP + r"""[_-]?session|session(?:[ _-]?(?:id|token|key|cookie))?)\b(?P<sep>[ \t]+)"""
    r"""(?P<q>["']?)(?P<val>[A-Za-z0-9_\-]{24,})\b""")
# What identifies a conversation or a run, not an owner's session.
_ID_LIKE = re.compile(r"(?i)^(?:spec|run|call|cand|candidate|builder|thr|thread|ticket|conv|T)-")

# (name, pattern, replacement). Order matters only where one match would hide
# another: longer, more specific shapes first.
_RULES: tuple[tuple[str, re.Pattern, Any], ...] = (
    ("private_key_block", re.compile(
        r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----[\s\S]{0,8000}?(?:-----END (?:[A-Z]+ )*PRIVATE KEY-----|$)"),
     "[redacted private_key_block]"),
    ("setup_link", re.compile(r"(?i)(?:#|%23)setup(?:=|%3D)[^\s\"'&<>)\]]+"), "#setup=[redacted setup link]"),
    ("url_secret", re.compile(
        r"(?i)([?&#](?:access_token|id_token|refresh_token|token|api_key|apikey|secret|client_secret|"
        r"password|code_verifier|session|sid|auth|signature|sig)=)[^&\s\"'<>)\]]+"),
     lambda m: m.group(1) + "[redacted url_secret]"),
    ("oauth_code", re.compile(r"(?i)([?&#]code=)[^&\s\"'<>)\]]{10,}"),
     lambda m: m.group(1) + "[redacted oauth_code]"),
    ("session_header", re.compile(
        r"(?i)\b(?P<name>x-" + _APP + "-session|" + _APP + r"[-_]session|x-api-key|api-key|x-auth-token|"
        r"proxy-authorization)(?P<sep>\s*[:=]\s*)(?P<val>[^\r\n\"',;]{4,})"),
     lambda m: m.group(0) if _benign(m.group("val")) else
     f"{m.group('name')}{m.group('sep')}[redacted header]"),
    # A cookie header carries several ``name=value`` pairs; the whole line goes,
    # whoever the cookies belong to.
    ("cookie_header", re.compile(
        r"(?i)\b(?P<name>set-cookie|cookie)(?P<sep>\s*[:=]\s*)(?P<val>[^\r\n\"']{4,})"),
     lambda m: m.group(0) if _benign(m.group("val")) else
     f"{m.group('name')}{m.group('sep')}[redacted header]"),
    ("authorization", re.compile(
        r"(?i)\b(?P<name>authorization)(?P<sep>\s*[:=]\s*)(?P<val>(?:bearer|basic|token|digest)?\s*[^\s\"',;]{4,})"),
     lambda m: m.group(0) if _benign(m.group("val")) else
     f"{m.group('name')}{m.group('sep')}[redacted authorization]"),
    # Needs a digit: "basic authentication" in prose is not a credential.
    ("bearer", re.compile(r"(?i)\b(bearer|basic)\s+(?=[A-Za-z0-9._~+/=\-]*\d)[A-Za-z0-9._~+/=\-]{12,}"),
     lambda m: m.group(1) + " [redacted token]"),
    ("verification_code", re.compile(
        r"(?i)\b((?:verification|confirmation|security|one[- ]?time|sign[- ]?in|log[- ]?in|login|access|"
        r"email|e-mail|mail)\s+(?:code|pin|passcode|password)\b[^0-9\n]{0,60}?)\b\d(?:[ -]?\d){3,7}\b"),
     lambda m: m.group(1) + "[redacted code]"),
    ("verification_code", re.compile(
        r"(?i)\b(code\s+(?:is|was|:|=)\s*)\d(?:[ -]?\d){4,7}\b"),
     lambda m: m.group(1) + "[redacted code]"),
    ("session_assign", _SESSION_ASSIGN, None),
    ("session_bare", _SESSION_BARE, None),
    # A Z.ai key is ``<hex id>.<secret>``. The legacy "Compatible" key's id was
    # 32 lowercase hex; a newer "Coding Plan"/"Standard" key keeps the shape but
    # its id may be longer and mixed case, so the id is matched as 24 to 64 hex
    # of either case. The ``.`` and an 8+ character secret are still required, so
    # a bare 32-hex git sha with no dot is not redacted. (Any ``sk-``-style Z.ai
    # token is caught by the ``api_key`` rule below.)
    ("zai_key", re.compile(r"\b[0-9a-fA-F]{24,64}\.[A-Za-z0-9_\-]{8,}\b"), "[redacted zai_key]"),
    # The owner's password, as the owner record stores it (harness.access.passwords).
    ("password_hash", re.compile(r"\bscrypt\$\d{1,2}\$\d{1,2}\$\d\$[A-Za-z0-9+/]{8,}\$[A-Za-z0-9+/]{16,}"),
     "[redacted password_hash]"),
    ("hx_grant", re.compile(r"\bhx-[A-Za-z0-9_\-]{16,}\b"), "[redacted hx_grant]"),
    ("anthropic_key", re.compile(r"\bsk-ant-[0-9A-Za-z_\-]{8,}\b"), "[redacted anthropic_key]"),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), "[redacted api_key]"),
    ("google_token", re.compile(r"\b(?:ya29\.[A-Za-z0-9_\-]{20,}|1//[A-Za-z0-9_\-]{30,})"),
     "[redacted google_token]"),
    ("package_token", re.compile(r"\b(?:hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{30,}|glpat-[A-Za-z0-9_\-]{20,}|"
                                 r"pypi-[A-Za-z0-9_\-]{40,})\b"), "[redacted package_token]"),
    ("env_credential", re.compile(rf"\b(?P<name>{_NAME})(?P<sep>\s*[=:]\s*){_VALUE}"), None),
    ("quoted_credential", re.compile(
        r"""(?i)(?P<name>\\?["']?(?:api[_-]?key|apikey|secret|client[_-]?secret|password|passwd|passphrase|"""
        r"""token|[a-z_]*_token|authorization|cookie|private[_-]?key)\\?["']?)(?P<sep>\s*[:=]\s*)"""
        r"""(?P<q>\\?["'])(?P<val>[^"'\\\n]{6,})(?P=q)"""),
     None),
)


# Returns: The secret scan's compiled (name, pattern) list from
#   harness.checks.secrets, imported lazily so this module does not import
#   harness.checks at import time.
def _shape_rules() -> tuple[tuple[str, re.Pattern], ...]:
    from harness.checks.secrets import _COMPILED

    return tuple(_COMPILED)


# A key that says what its value is. Compared normalised: lowercase, "-" as "_".
_SECRET_KEY = re.compile(
    r"(?:^|_)(?:api_?key|apikey|secret|client_secret|password|passwd|passphrase|authorization|"
    r"proxy_authorization|cookie|set_cookie|credentials?|private_key|signing_key|access_key|"
    r"bearer|otp|passcode|verification_code|login_code|email_code|mail_code|sign_in_code|"
    r"session_token|session_cookie|" + _APP + "_session|x_" + _APP + r"_session|x_api_key|setup_token|setup_link|"
    r"grant_token|plan_key|binding|smtp_password|password_hash|confirm_password|new_password|"
    r"current_password|new_code)(?:$|_)|(?:^|_)token$")
# Keys whose values only look like secrets: digests and identifiers the report
# exists to carry.
_NOT_SECRET_KEY = re.compile(r"(?:sha\d*|digest|hash|checksum|fingerprint|_id$|^id$|tokens?_(?:in|out|used|ceiling|limit|count)"
                             r"|(?:input|output|cached|cache|total|max|prompt|completion|reasoning)_tokens?$)")


# Returns: True when a key name says its value is a secret (api_key, password, token, ...),
#   compared lowercase with "-" and spaces as "_", and not a digest, id or token count.
def secret_key(key: object) -> bool:
    k = str(key).lower().replace("-", "_").replace(" ", "_")
    return bool(_SECRET_KEY.search(k)) and not _NOT_SECRET_KEY.search(k)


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

        found.update(run_keys.all_values())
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


# Words that mean a string is about signing in; a mail's other tell-tales
# only count for digits that stand alone on their line.
_SIGNIN_CUE = re.compile(
    r"(?i)\b(?:codes?|otp|pass-?codes?|verification|verify|verifying|sign[ -]?in|log[ -]?in|login|"
    r"one[ -]?time|2fa|mfa)\b")
_MAIL_CUE = re.compile(
    r"(?i)\b(?:expires? (?:in|after)|do not share|don'?t share|did(?: not|n'?t) request)\b")
# What makes a record line about a sign-in code: a sign-in word, a mail's code
# phrasing, or a value named as a code ("code": "482913", otp=482913). The
# bare word "code" ("experiment code", "a code change") does not.
# Used by: harness.context.project_sources.
SIGN_IN_LINE = re.compile(
    r"(?i)\b(?:otp|pass-?codes?|verification|verify|verifying|sign[ -]?in|log[ -]?in|login|"
    r"one[ -]?time|2fa|mfa)\b"
    r"|\b(?:\w*_)?(?:codes?|otp|pin|pass-?codes?)[\"']?\s*[:=]\s*[\"']?\d(?:[ -]?\d){3,7}\b")
# 4-8 digits, alone (``123 456`` and ``1234-5678`` allowed), not part of a word,
# a decimal, a version, a date, a host:port or a longer number.
_CODE_GROUP = re.compile(
    r"(?<![\w.\-/@#$%+,])(?:\d{3,4}[ -]\d{3,4}|\d{4,8})(?![\w@/#%$]|[.\-:,]\d)")
# What the digits are the answer to, when it is not a code.
_COUNT_WORD = re.compile(
    r"(?i)^(?:ports?|pids?|ppid|uid|gid|lines?|rows?|cols?|columns?|count|counts|total|size|sizes|bytes?|"
    r"tokens?_\w+|\w+_tokens|tokens|usd|cost|ids?|nr|num|number|ticket|issues?|pr|pulls?|bugs?|steps?|"
    r"rounds?|attempts?|versions?|ver|v|build|runs?|calls?|index|offset|limit|max|min|timeout|seq|rev|"
    r"revision|commit|pages?|retr(?:y|ies)|width|height|depth|elapsed|duration|ms|epoch|"
    r"\w+_(?:ms|id|ids|count|total|size|bytes|at|port|pid|usd|ts))$")
# A name that says the digits ARE a code.
_CODE_WORD = re.compile(r"(?i)^(?:\w*_)?(?:codes?|otp|pass-?codes?|pin|token|verification|2fa|mfa)$")
_UNIT_AFTER = re.compile(
    r"(?i)^\s*(?:ms|msec|secs?|s|seconds?|min|mins|minutes?|hours?|hrs?|days?|bytes?|[kmgt]i?b|tokens?|"
    r"chars?|characters?|lines?|files?|rows?|requests?|calls?|items?|errors?|warnings?|tests?|times|"
    r"x|%|k|m|usd|dollars?|cents?|passed|failed|skipped|found|matches|entries|records|events|runs|users|"
    r"attempts|retries|hits|misses|total)\b|^\s*%")
# A string about a failure: 4-5 digits there are most likely a provider's or
# program's error code ("HTTP 429, code 1302"), which a report must keep.
_ERROR_CONTEXT = re.compile(
    r"(?i)\b(?:http|https|status|exit|errno|errors?|err|exception|failed|failure|traceback|rate[ -]?limit|"
    r"quota|limit|signal)\b")


# Decides whether a digit group in a sign-in-related string is not a code: an 8-digit
#   date, a number followed by a unit, part of a list or time, a value named by a count
#   word or written directly after `name:`/`name=`, a short number in an error message,
#   or a year. Digits alone on their line are a code unless they form a date.
# Returns: True to keep the digits.
def _keeps_digits(group: str, before: str, after: str, *, errorish: bool, own_line: bool) -> bool:
    digits = re.sub(r"\D", "", group)
    if len(digits) == 8 and re.fullmatch(r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])", digits):
        return True
    if own_line:
        return False
    if _UNIT_AFTER.match(after):
        return True
    if re.search(r"\d[:,]$", before):
        return True
    tail = re.search(r"(\w+)[\"'\\]*(\s*)([:=#]?)(\s*)$", before)
    if tail:
        word, direct = tail.group(1), bool(tail.group(3)) and not tail.group(4)
        if _CODE_WORD.match(word):
            pass
        elif direct or _COUNT_WORD.match(word):
            return True
    if len(digits) <= 5 and errorish:
        return True
    return len(digits) == 4 and 1900 <= int(digits) <= 2100 and not (tail and _CODE_WORD.match(tail.group(1)))


# What Redactor.text made of the strings it has seen: (known values, rules, string) ->
# (result, counts it added). Bounded; strings longer than _MEMO_MAX_CHARS are not kept.
_TEXT_MEMO: dict = {}
_MEMO_ENTRIES = 4096
_MEMO_MAX_CHARS = 256


# Replaces secrets in text and in nested records. `counts` maps each rule's name to how
# many values it replaced, so a report can state what was removed (never the values).
# Known values are compiled once into one longest-first alternation.
class Redactor:
    # Inputs: known are exact secret values to remove (shorter than MIN_KNOWN are ignored).
    def __init__(self, known: Iterable[str] = ()) -> None:
        values = sorted({v for v in known if isinstance(v, str) and len(v) >= MIN_KNOWN},
                        key=len, reverse=True)
        self._known = re.compile("|".join(re.escape(v) for v in values)) if values else None
        self._shapes = _shape_rules()
        self._scope = (self._known.pattern if self._known is not None else "", id(_RULES),
                       hash(self._shapes))
        self.counts: Counter[str] = Counter()

    # ------------------------------------------------------------- text
    # Returns: `s` with each secret found replaced by a "[redacted ...]" placeholder: known
    #   values first, then the named rules (_RULES), the secret scan's shapes, and sign-in
    #   codes when the original string talks about signing in or reads like a sign-in mail.
    # Side effects: Adds each replacement to `counts`.
    def text(self, s: str) -> str:
        if not s:
            return s
        if len(s) > _MEMO_MAX_CHARS:
            return self._text(s)
        # The same titles and keys go through on every poll of a list: what a string came
        # to, and what it added to the counts, is kept for the same known values and rules.
        key = (self._scope, s)
        hit = _TEXT_MEMO.get(key)
        if hit is None:
            held, self.counts = self.counts, Counter()
            try:
                out = self._text(s)
                delta = self.counts
            finally:
                self.counts = held
            if len(_TEXT_MEMO) >= _MEMO_ENTRIES:
                _TEXT_MEMO.clear()
            _TEXT_MEMO[key] = hit = (out, delta)
        for name, n in hit[1].items():
            self.counts[name] += n
        return hit[0]

    # Returns: text() without the memo.
    def _text(self, s: str) -> str:
        out = s
        if self._known is not None:
            out, n = self._known.subn("[redacted known secret]", out)
            if n:
                self.counts["known_secret"] += n
        for name, rx, repl in _RULES:
            if repl is None:
                handler = {"session_assign": self._session, "session_bare": self._session}.get(name)
                out = rx.sub(handler or self._assignment(name), out)
                continue
            out, n = rx.subn(repl, out)
            if n:
                self.counts[name] += n
        for name, rx in self._shapes:
            out, n = rx.subn(f"[redacted {name}]", out)
            if n:
                self.counts[name] += n
        if _SIGNIN_CUE.search(s) or _MAIL_CUE.search(s):
            out = self._sign_in_codes(s, out)
        return out

    # Replacement for a session id after its name: kept when the value is an answer
    #   ("none"), one of Haskap's own conversation or run ids, or too plain a word; after a
    #   ":" without quotes only a value of 16 or more characters with a digit counts.
    # Returns: The match unchanged, or the name and separator with "[redacted session]".
    def _session(self, m: re.Match) -> str:
        val = m.group("val")
        if val.lower() in _NOT_A_VALUE or _ID_LIKE.match(val):
            return m.group(0)
        has_digit = any(c.isdigit() for c in val)
        if not (has_digit or re.fullmatch(r"[0-9a-fA-F]+", val) or len(val) >= 24):
            return m.group(0)
        sep = m.group("sep")
        if "=" not in sep and not m.group("q") and not (has_digit and len(val) >= 16):
            return m.group(0)
        self.counts["session_id"] += 1
        return f"{m.group('name')}{sep}{m.group('q')}[redacted session]"

    # Replaces standalone 4-8 digit groups in a string about signing in.
    # Inputs: original decides the context (sign-in cue, error context); text is what is cleaned.
    # Returns: The cleaned text. Digits on their own line are replaced even without a cue;
    #   counts, ids, ports, sizes, versions, dates and error codes keep their digits (_keeps_digits).
    def _sign_in_codes(self, original: str, text: str) -> str:
        cue = bool(_SIGNIN_CUE.search(original))
        errorish = bool(_ERROR_CONTEXT.search(original))

        # Replacement for one digit group: decides from its line's text before and after it.
        def repl(m: re.Match) -> str:
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_end = text.find("\n", m.end())
            before = text[line_start:m.start()]
            after = text[m.end():len(text) if line_end < 0 else line_end]
            own_line = not before.strip() and not after.strip()
            if not (cue or own_line):
                return m.group(0)
            if _keeps_digits(m.group(0), before, after, errorish=errorish, own_line=own_line):
                return m.group(0)
            self.counts["verification_code"] += 1
            return "[redacted code]"
        return _CODE_GROUP.sub(repl, text)

    # Returns: A replacement function for `NAME=value` and `"name": "value"` matches of rule
    #   `rule`: the name stays, the value becomes "[redacted credential]" (quotes kept), and a
    #   benign value ("missing") is left.
    def _assignment(self, rule: str) -> Callable[[re.Match], str]:
        # Replacement for one assignment match; counts it under `rule`.
        def repl(m: re.Match) -> str:
            groups = m.groupdict()
            val = (groups.get("val") or groups.get("ph") or groups.get("dq") or groups.get("sq")
                   or groups.get("bare") or "")
            if _benign(val):
                return m.group(0)
            self.counts[rule] += 1
            quote = groups.get("q") or ('"' if groups.get("dq") else "'" if groups.get("sq") else "")
            return f"{m.group('name')}{m.group('sep')}{quote}[redacted credential]{quote}"
        return repl

    # ------------------------------------------------------------ values
    # Returns: `obj` with the same shape: every string cleaned with `text`, dict keys cleaned,
    #   a non-empty string or a number under a secret-named key replaced whatever it looks
    #   like, a 6-digit string under a code-named key replaced; tuples become lists.
    def value(self, obj: Any, _key: object = "") -> Any:
        if isinstance(obj, str):
            if _key != "" and secret_key(_key) and obj and not _PLACEHOLDER.match(obj) \
                    and obj.lower() not in _NOT_A_VALUE:
                self.counts["secret_key"] += 1
                return "[redacted " + re.sub(r"[^a-z0-9]+", "_", str(_key).lower()).strip("_")[:40] + "]"
            # A sign-in code under a key that says so ("code": "482913"): only
            # the digits a code is, so an exit code or an error code of a few
            # digits under another key stays.
            if isinstance(_key, str) and _CODE_WORD.match(_key) and re.fullmatch(r"\d{6}", obj.strip()):
                self.counts["verification_code"] += 1
                return "[redacted code]"
            return self.text(obj)
        if isinstance(obj, dict):
            return {self.text(k) if isinstance(k, str) else k: self.value(v, k)
                    for k, v in obj.items()}
        if isinstance(obj, list | tuple):
            return [self.value(v, _key) for v in obj]
        if isinstance(obj, int | float) and not isinstance(obj, bool) and _key != "" and secret_key(_key):
            self.counts["secret_key"] += 1
            return "[redacted " + re.sub(r"[^a-z0-9]+", "_", str(_key).lower()).strip("_")[:40] + "]"
        return obj

    # Returns: `obj` with secret shapes and held values removed from every string, and nothing
    #   else touched: no key name decides anything, so counts, ids and digests stay exactly as
    #   they were. For page payloads with many free-text fields. Tuples become lists.
    def free_text(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, dict):
            return {self.text(k) if isinstance(k, str) else k: self.free_text(v) for k, v in obj.items()}
        if isinstance(obj, list | tuple):
            return [self.free_text(v) for v in obj]
        return obj

    # Returns: {"values_removed": total, "by_rule": counts}.
    def summary(self) -> dict:
        return {"values_removed": int(sum(self.counts.values())), "by_rule": dict(self.counts)}


# Returns: `text` with secret-shaped strings and any `known` secret replaced.
def redact(text: str, *, known: Iterable[str] = ()) -> str:
    return Redactor(known).text(text)
