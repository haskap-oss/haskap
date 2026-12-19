# harness/providers/search/refusals.py
# Purpose: Keeps, between runs, a provider's refusal of search for a subscription sign-in, and Check again.
# Used by: harness.providers.search.helper_search, harness.providers.search.key_search,
#   harness.providers.search.native, harness.providers.search.routes,
#   harness.runtime.search_settings, harness.subscription.broker and 2 other modules.

# Keeps, between runs, that a provider refused search for a subscription's sign-in (for
# example a ChatGPT plan's search refused with HTTP 401 at the provider's OAuth
# boundary). That is not a usage limit or a dropped connection: the sign-in keeps working
# for model requests while every search on it is refused. The refusal is kept in
# <state>/search-refusals.json, keyed by connection, with the runtime and its pinned
# version, the reason, the kind, when and the source (run or check), and a digest of the
# sign-in (signin_of).
# harness.providers.search.routes reports such a route as REFUSED (words) until the pinned
# runtime version changes, the sign-in changes (another account, plan, key or a new
# connection, as far as the local record shows), or the person chooses Check again
# (check_again: one bounded helper search, the only probe this module sends). A search
# that goes through is kept as confirmed and clears the refusal.
# A sandboxed run reads what its supervisor knew (ENV); a refusal it meets itself and
# cannot write is kept in this process for the rest of the run (_HERE).
# Reasons are the provider's own words, cut short, with tokens and keys redacted
# (clean, own_words); never the sentence words() wraps them in.

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path

NAME = "search-refusals.json"
# What a sandboxed run's supervisor knew when it started the run: JSON of
# ``{connection: entry}`` (``all_current``).
ENV = "HASKAP_SEARCH_REFUSALS"
MAX_REASON = 300

# connection -> (who refuses, the sign-in, the runtime's name, its toolchain)
_WHO = {"chatgpt": ("OpenAI", "ChatGPT sign-in", "Codex", "codex"),
        "claude-code": ("Anthropic", "Claude sign-in", "Claude Code", "claude_code"),
        "kimi-code": ("Kimi", "Kimi Code sign-in", "Kimi Code CLI", "kimi_code"),
        "glm-coding": ("Z.ai", "GLM Coding Plan key", "Claude Code", "claude_code"),
        "copilot": ("GitHub", "Copilot sign-in", "GitHub Copilot CLI", "copilot"),
        # An API key's (harness.providers.search.key_search): no runtime runs it, so a refusal
        # stands until the key changes or the person chooses it again in Settings.
        "kimi": ("Kimi", "API key", "", ""), "glm": ("Z.ai", "API key", "", ""),
        "openrouter": ("OpenRouter", "API key", "", ""),
        "openai": ("OpenAI", "API key", "", ""), "anthropic": ("Anthropic", "API key", "", "")}



# Returns: who refuses a search on ``connection``, by name ("OpenAI"); "" for an unknown one.
def who(connection: str) -> str:
    return _WHO.get(connection, ("",))[0]


# The way each runtime searches, kept with a refusal: one given to another way says nothing of the
# way used now (Codex's standalone endpoint, refused where OpenAI's hosted tool is documented:
# harness.subscription.codex_runtime).
_WAY = {"chatgpt": "hosted"}


# A refusal kept in this process when the state could not be written (a
# sandboxed run): for the rest of the run only.
_HERE: dict[str, dict] = {}
_LOCK = threading.Lock()


# Returns the path of the refusal record in the state directory.
def _path() -> Path:
    from harness import paths

    return paths.state_dir() / NAME


# Returns a short digest (16 hex characters of SHA-256) of the non-secret local record of
# the sign-in a connection searches with: account, plan or subscription, and when it was
# connected; for the GLM Coding Plan, the key's fingerprint. "" when none can be read
# here (for example inside a run's sandbox) or for an unknown connection.
def signin_of(connection: str) -> str:
    import hashlib

    fields: dict = {}
    try:
        if connection == "chatgpt":
            from harness.subscription import store

            pub = store.public("openai")
            if pub.get("connected"):
                fields = {k: pub.get(k) for k in ("email", "plan", "connected_at", "kind")}
        elif connection == "claude-code":
            from harness.subscription import claude_signin

            acc = claude_signin.account() or {}
            fields = {k: acc.get(k) for k in ("email", "org", "subscription", "auth_method",
                                              "connected_at")} if acc else {}
        elif connection == "kimi-code":
            from harness.subscription import kimi_signin

            acc = kimi_signin.account() or {}
            fields = {k: acc.get(k) for k in ("account", "level", "region", "connected_at")
                      } if acc else {}
        elif connection == "glm-coding":
            from harness.subscription import glm_coding

            fp = glm_coding.fingerprint()
            fields = {"key": fp} if fp else {}
        elif connection == "copilot":
            from harness.subscription import copilot_signin

            acc = copilot_signin.account() or {}
            fields = {k: acc.get(k) for k in ("account", "plan", "sku", "connected_at")
                      } if acc else {}
        elif not _WHO.get(connection, ("", "", "", ""))[3]:
            from harness.runtime import provider_keys

            key, _source = provider_keys.effective_key(connection)
            fields = {"key": provider_keys.fingerprint(key)} if key else {}
    except Exception:  # noqa: BLE001 - an unreadable record: not known here
        fields = {}
    if not any(v not in (None, "") for v in fields.values()):
        return ""
    raw = json.dumps(fields, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# Returns (the runtime's name, its pinned version from toolchains.declared()) for a
# connection; ("", "") for one without its own runtime.
def runtime_of(connection: str) -> tuple[str, str]:
    who = _WHO.get(connection)
    if who is None or not who[3]:
        return "", ""
    from harness.runtime import toolchains

    decl = toolchains.declared().get(who[3]) or {}
    return who[2], str(decl.get("version") or "")


# ------------------------------------------------------------------ reasons

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_HTTP = re.compile(r"\bhttp (\d{3})((?: [A-Za-z]+)*)(?=:|\s*$)", re.IGNORECASE)
_FIELD = re.compile(r'\\*"(message|type|code)\\*"\s*:\s*\\*"((?:[^"\\]|\\.)*?)\\*"')


# Returns provider text fit to keep and show: terminal colours removed, Bearer tokens and
# other secrets redacted, whitespace collapsed to one line, at most limit characters.
def clean(text: str, limit: int = MAX_REASON) -> str:
    from harness.record.redaction import redact

    text = _ANSI.sub("", str(text or ""))
    text = re.sub(r"(?i)\bbearer\s+\S+", "Bearer [redacted]", text)
    text = " ".join(redact(text).split())
    return text[:limit]


# The sentence ``words`` says a refusal in, up to the provider's own words.
_WHO_RE = "|".join(re.escape(w[0]) for w in _WHO.values())
_SIGNIN_RE = "|".join(re.escape(w[1]) for w in _WHO.values())
_SAID = re.compile(rf"^(?:{_WHO_RE}|The provider) refused search for this "
                   rf"(?:{_SIGNIN_RE}|sign-in)(?: on [^:]{{1,80}})?: ")


# Returns the provider's own words of a refusal (clean), with every leading copy of the
# sentence words() wraps them in removed, at most MAX_REASON characters.
def own_words(reason: str) -> str:
    text = clean(reason, limit=8 * MAX_REASON)
    while (m := _SAID.match(text)) is not None and text[m.end():].strip():
        text = text[m.end():].strip()
    return text[:MAX_REASON]


# Returns the provider's reason for a failed search from a runtime's error output lines
# (the last line naming an HTTP status), as "http <status> <text>: <message> (type ...,
# code ...)", cleaned; "" when no line names an HTTP status.
def reason_from(lines) -> str:
    for raw in reversed(list(lines or [])):
        line = _ANSI.sub("", str(raw or ""))
        m = _HTTP.search(line)
        if m is None:
            continue
        head = f"http {m.group(1)}" + (f" {m.group(2).strip()}" if m.group(2).strip() else "")
        fields = {}
        for k, v in _FIELD.findall(line[m.end():]):
            fields.setdefault(k, v.replace('\\"', '"').strip())
        tail = ", ".join(f"{k} {fields[k]}" for k in ("type", "code") if fields.get(k))
        msg = fields.get("message", "")
        return clean(head + (f": {msg}" if msg else "") + (f" ({tail})" if tail else ""))
    return ""


# Classifies a failed search's message by keywords and status codes: "refused" (401,
# 403, the OAuth boundary, not eligible, unauthorized, forbidden, or denied and similar),
# "timeout", "quota" (429 and usage-limit words), "cancelled", or "failed".
def kind_of(message: str) -> str:
    m = (message or "").lower()
    status = re.search(r"\b(?:http |status[: ]+)?(401|403|429)\b", m)
    if "rejected_by_hardened_oauth_boundary" in m or "not_eligible" in m or (
            status and status.group(1) in ("401", "403")) or any(
            w in m for w in ("unauthorized", "forbidden", "not authorized")):
        return "refused"
    if any(w in m for w in ("timed out", "timeout", "deadline", "time limit")):
        return "timeout"
    if (status and status.group(1) == "429") or any(
            w in m for w in ("quota", "limit", "too many", "too_many_requests", "exhausted",
                             "1308", "1113")):
        return "quota"
    if any(w in m for w in ("cancel", "interrupt", "stopped")):
        return "cancelled"
    if any(w in m for w in ("denied", "refused", "not allowed", "permission",
                             "disabled by your organization")):
        return "refused"
    return "failed"


# ------------------------------------------------------------------ the record

# Returns one section of the record ("refusals" or "confirmed") as {connection: entry};
# {} when the file is missing or unreadable.
def _read(section: str = "refusals") -> dict:
    try:
        doc = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    got = doc.get(section) if isinstance(doc, dict) else None
    return {k: v for k, v in (got or {}).items() if isinstance(v, dict)} \
        if isinstance(got, dict) else {}


# Returns the refusals a sandboxed run's supervisor passed in ENV; {} when none or
# unreadable.
def _told() -> dict:
    raw = os.environ.get(ENV)
    if not raw:
        return {}
    try:
        got = json.loads(raw)
    except ValueError:
        return {}
    return {k: v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


# Returns the refusal in force for a connection, or None. Sources in order: what the
# supervisor passed (ENV), this process's _HERE, the record. An entry counts only when
# its runtime version is the one pinned now, it was given to the way that runtime searches now
# (_WAY), and (except the supervisor's, checked
# there) when its sign-in digest matches the sign-in now or the sign-in cannot be read.
def current(connection: str) -> dict | None:
    if connection not in _WHO:
        return None
    _name, version = runtime_of(connection)
    with _LOCK:
        here = _HERE.get(connection)
    told = _told().get(connection)
    now = None
    for entry in (told, here, _read().get(connection)):
        if not entry or str(entry.get("runtime_version") or "") != version \
                or entry.get("way") != _WAY.get(connection):
            continue
        if entry is not told and entry.get("signin"):
            # Refused for one authorization: not assumed of another. (What a
            # run's supervisor told it was checked out there.)
            now = signin_of(connection) if now is None else now
            if now and now != entry["signin"]:
                continue
        return entry
    return None


# Returns the refusal as the pages say it ("<who> refused search for this <sign-in> on
# <runtime> <version>: <reason>"), or "" for no entry.
def words(connection: str, entry: dict | None) -> str:
    if not entry:
        return ""
    who, signin, _rt, _tc = _WHO.get(connection, ("The provider", "sign-in", "", ""))
    runtime = str(entry.get("runtime") or "")
    version = str(entry.get("runtime_version") or "")
    on = f" on {runtime} {version}".rstrip() if runtime else ""
    why = (own_words(str(entry.get("reason") or "")) or "no reason was given").rstrip(".")
    return f"{who} refused search for this {signin}{on}: {why}"


# Records that the provider refused search for a connection's sign-in on the runtime
# version pinned now.
# Returns: the entry written, or None for a connection without its own runtime.
# Side effects: writes the record file; when that fails with OSError (a sandboxed run),
#   keeps the entry in this process (_HERE) instead.
def record(connection: str, reason: str, *, source: str = "run") -> dict | None:
    if connection not in _WHO:
        return None
    runtime, version = runtime_of(connection)
    entry = {"runtime": runtime, "runtime_version": version, "reason": own_words(reason),
             "kind": "refused", "source": source,
             "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}
    if connection in _WAY:
        entry["way"] = _WAY[connection]
    signin = signin_of(connection)
    if signin:
        entry["signin"] = signin
    try:
        _write(connection, entry)
    except OSError:
        # A sandboxed run cannot write the state: kept for the rest of the
        # run here; the supervisor's broker keeps it for good.
        with _LOCK:
            _HERE[connection] = entry
    return entry


# Records that a search on a connection went through: clears any refusal and keeps a
# confirmed entry for the runtime version and sign-in now. Only this marks a sign-in as
# allowed to search. Write errors are ignored.
def confirm(connection: str) -> None:
    if connection not in _WHO:
        return
    clear(connection)
    _r, version = runtime_of(connection)
    entry = {"runtime_version": version, "signin": signin_of(connection),
             "at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())}
    with contextlib.suppress(OSError):
        _write(connection, entry, "confirmed")


# Returns the confirmed entry for a connection when it is for the runtime version pinned
# now and its sign-in digest does not differ from the sign-in now; else None.
def confirmed(connection: str) -> dict | None:
    if connection not in _WHO:
        return None
    entry = _read("confirmed").get(connection)
    if not entry:
        return None
    _r, version = runtime_of(connection)
    if str(entry.get("runtime_version") or "") != version:
        return None
    now = signin_of(connection)
    if entry.get("signin") and now and now != entry["signin"]:
        return None
    return entry


# Forgets a connection's refusal, in this process and in the record (write errors
# ignored).
def clear(connection: str) -> None:
    with _LOCK:
        _HERE.pop(connection, None)
    with contextlib.suppress(OSError):
        _write(connection, None)


# Sets (or, with entry None, removes) a connection's entry in one section of the record,
# under an exclusive flock on a sibling lock file, written with
# private_json.write_json.
# Errors: OSError when the state cannot be written.
def _write(connection: str, entry: dict | None, section: str = "refusals") -> None:
    from harness.runtime import private_json

    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(NAME + ".lock")
    from harness.runtime import file_lock

    with open(lock, "a", encoding="utf-8") as fh:
        file_lock.flock(fh.fileno(), file_lock.LOCK_EX)
        try:
            doc = {s: _read(s) for s in ("refusals", "confirmed")}
            got = doc[section]
            if entry is None:
                if connection not in got:
                    return
                got.pop(connection, None)
            else:
                got[connection] = entry
            private_json.write_json(path, {"version": 1, **doc})
        finally:
            file_lock.flock(fh.fileno(), file_lock.LOCK_UN)


# Records the refusal a runtime's failed webSearch item reports, when its message is a
# refusal; a search stopped at the session's own allowance (search_cap.is_limit) is not
# one. Returns the entry, or None.
def note_item(connection: str, item: dict) -> dict | None:
    if not isinstance(item, dict) or item.get("type") != "webSearch" \
            or item.get("status") != "failed":
        return None
    from harness.subscription import search_cap

    if search_cap.is_limit(item):
        return None     # stopped at the session's allowance: not the provider's
    why = str((item.get("error") or {}).get("message") or "")
    if kind_of(why) != "refused":
        return None
    return record(connection, why)


# ------------------------------------------------------------------ Check again

CHECK_QUERY = "Haskap web search check"
# Check again's model requests, outside any run or conversation: counted in a
# request ledger of their own (harness.subscription.request_ledger) in the
# state folder, reserved at the helper's bound before it is sent.
CHECKS_LEDGER = "search-checks"


# Runs the person's Check again (_check_again) with its model requests on the record.
# Returns: _check_again's result.
# Side effects: in the "search-checks" request ledger in the state folder, reserves
#   HELPER_MAX_REQUESTS before anything is sent and settles with the requests the
#   helper's turn reported (0 when it was refused before a helper was asked; the full
#   bound, marked unreported, when it reported nothing).
def check_again(connection: str, *, session=None, timeout: float | None = None,
                rts=None) -> dict:
    from harness import paths
    from harness.providers.search import routes
    from harness.subscription import request_ledger

    book = request_ledger.Book(paths.state_dir() / CHECKS_LEDGER)
    rid, bound = request_ledger.new_id(), int(routes.HELPER_MAX_REQUESTS)
    with book.tx() as tx:
        tx.append({"op": "reserve", "id": rid, "n": bound,
                   "call": {"role": "search_check", "connection": connection}})
    out: dict = {}
    try:
        out = _check_again(connection, session=session, timeout=timeout, rts=rts)
        return out
    finally:
        n = ((out or {}).get("usage") or {}).get("requests")
        # Refused before a helper was asked: nothing was sent.
        unsent = (out or {}).get("outcome") in ("unsupported", "unavailable")
        with book.tx() as tx:
            tx.append({"op": "settle", "id": rid,
                       "spent": 0 if unsent else n if isinstance(n, int) else bound,
                       **({} if unsent or isinstance(n, int) else {"unreported": True})})


# Sends one bounded search on a subscription connection through a helper turn
# (helper_search.RuntimeSearch with a counter of one), ignoring the recorded refusal.
# Returns: {"ok", "outcome", "reason"} (plus usage, and results when it searched). A
#   search that goes through is confirmed (and the refusal cleared); a refusal is
#   recorded again with source "check" and the provider's own words; any other failure
#   leaves the record as it was. Outcome "unsupported" for a non-subscription
#   connection and "unavailable" for a route that cannot search now (nothing sent).
# Side effects: a helper turn on the subscription; writes the refusal record.
def _check_again(connection: str, *, session=None, timeout: float | None = None,
                 rts=None) -> dict:
    from harness.providers.search import helper_search as hs
    from harness.providers.search import routes
    from harness.providers.search.search import SearchError

    if connection not in routes.SUBSCRIPTION_ROUTES:
        return {"ok": False, "outcome": "unsupported",
                "reason": "only a subscription's own search can be checked"}
    route = routes.route_for(connection, rts, with_refusal=False)
    if not route.available:
        return {"ok": False, "outcome": "unavailable", "reason": f"{route.name}: {route.reason}"}
    search = hs.RuntimeSearch(route, model=routes.helper_model(connection),
                              counter=hs.SearchCounter(limit=1), session=session,
                              timeout=timeout or routes.HELPER_TIMEOUT_SECONDS,
                              max_requests=routes.HELPER_MAX_REQUESTS,
                              status=lambda: routes.route_for(connection, rts, with_refusal=False))
    try:
        found = search.search(CHECK_QUERY, 1)
    except hs.SearchRefused as exc:
        # Kept as the person's check, not a run's search (the helper's own
        # record of it says "run"). The provider's own words only, never
        # ``exc.reason``: that is the sentence shown about them ("OpenAI
        # refused search for ...: <words>"), which kept would be said twice.
        cur = current(connection) or {}
        why = exc.provider_reason or str(cur.get("reason") or "")
        if why:
            record(connection, why, source="check")
        return {"ok": False, "outcome": "refused", "reason": exc.reason,
                "usage": search.last.get("usage")}
    except SearchError as exc:
        return {"ok": False, "outcome": hs.failure_kind(exc), "reason": exc.reason,
                "usage": search.last.get("usage")}
    confirm(connection)
    return {"ok": True, "outcome": "searched", "reason": "", "results": len(found.hits),
            "usage": search.last.get("usage")}
