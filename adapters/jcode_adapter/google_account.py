# adapters/jcode_adapter/google_account.py
# Purpose: jcode's mail and calendar tools on the person's own Google account. jcode speaks to
#   Google's two addresses itself; in its jail those are Haskap's (shim/haskap_jcode_way.mjs), which
#   hands each request here, on this computer, where the account's token is added and the request
#   sent. The jail never holds the token (its own file of it says so: ``placeholder``). Reading goes
#   straight through. Everything else (send, draft, delete, trash, labels, events) is first shown to
#   the person whole, as Google would get it: a mail's headers, text and attachments; the mail or
#   event a request names by its id, read from Google. The kinds that send nothing to anyone and
#   can be undone, they may allow for the rest of the run.
# Used by: adapters/jcode_adapter/sender.py (ask_google), adapters/jcode_adapter/runner.py
#   (services, placeholder, HOSTS), tests/entries/test_jcode_google.py.

from __future__ import annotations

import base64
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from email import message_from_bytes, policy

from adapters.jcode_adapter import asking

ACCOUNT = "jcode-google"
TOKEN = "JCODE_GOOGLE_TOKEN"
RECORD = "google.jsonl"
GMAIL, CALENDAR = "gmail.googleapis.com", "www.googleapis.com"
HOSTS = (GMAIL, CALENDAR)
# The parts of each address its tools use (crates/jcode-base/src/{gmail,google_calendar}.rs).
MINE = {GMAIL: "/gmail/v1/users/me/", CALENDAR: "/calendar/v3/"}
SCOPE = "https://www.googleapis.com/auth/"
TIMEOUT_S = 60
# What a request's address may add, and a change of labels say, for a change like the others of its
# kind (jcode's own tools say no more).
PLAIN = frozenset({"sendUpdates", "text"})
LABELS = frozenset({"addLabelIds", "removeLabelIds"})
# What the person allowed for the rest of the run, by the run's folder of senders (kept here, where
# the jail cannot write).
_ALLOWED: dict[str, set[str]] = {}
_LOCK = threading.Lock()


# Returns: What the connected account lets jcode do, as its own token file says it (its services,
#   and "full" or, without sending and filing, "readonly"); ((), "") when it is not connected.
def services() -> tuple[tuple[str, ...], str]:
    from harness.entries import accounts, mcp_oauth

    if not accounts.connected(ACCOUNT):
        return (), ""
    may = {s.removeprefix(SCOPE) for s in mcp_oauth.granted(ACCOUNT)}
    out = (*(["gmail"] if "gmail.readonly" in may or "gmail.modify" in may else []),
           *(["calendar"] if "calendar.events" in may else []))
    return out, "full" if {"gmail.send", "gmail.modify"} <= may else "readonly"


# Returns: The token file jcode reads (google_oauth.json) with no token in it: words that say so,
#   and an end so far off that it never asks for another.
def placeholder() -> str:
    offered, tier = services()
    said = "Haskap adds the real one outside this sandbox"
    return json.dumps({"access_token": said, "refresh_token": said, "expires_at": 32503680000000,
                       "tier": tier, "email": None, "services": list(offered)}, indent=1) + "\n"


# Sends ``method`` ``url`` with ``body`` and the account's token to Google.
# Returns: (its status, its content type, its answer).
# Errors: ConnectionError when the account has no token or Google does not answer.
def _google(ctx, method: str, url: str, body: str | None = None) -> tuple[int, str, bytes]:
    from harness.entries import accounts
    from harness.runtime.egress_guard import urlopen

    token = accounts.env_for(ctx.entry.manifest).get(TOKEN)
    if not token:
        raise ConnectionError("the Google account is not connected: sign in again on jcode's page")
    req = urllib.request.Request(url, method=method, data=None if body is None else body.encode(),
                                 headers={"Authorization": f"Bearer {token}",
                                          "Accept": "application/json",
                                          "Content-Type": "application/json"})
    if body is None and method in ("POST", "PUT", "PATCH"):
        req.data = b""
    try:
        with urlopen(req, timeout=TIMEOUT_S, redirects=False) as r:
            return r.status, r.headers.get("Content-Type") or "", r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type") or "", exc.read()
    except OSError as exc:
        raise ConnectionError(f"Google did not answer ({exc})") from exc


# Returns: The object at ``path`` of ``host``, read from Google; {} when it cannot be.
def _read(ctx, host: str, path: str, query: str = "") -> dict:
    status, _type, said = _google(ctx, "GET", urllib.parse.urlunsplit(
        ("https", host, path, query, "")))
    try:
        doc = json.loads(said) if status == 200 else {}
    except ValueError:
        doc = {}
    return doc if isinstance(doc, dict) else {}


# Returns: The mail ``raw`` (Gmail's base64url of it) in words: every header, every text in it, and
#   the name, kind and size of each attachment; the bytes themselves when it is no mail.
def mail(raw: str) -> str:
    try:
        text = str(raw or "").rstrip("=")
        # (Nothing but its own letters: what is left out here, Google might read.)
        data = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except ValueError:
        return str(raw)
    msg = message_from_bytes(data, policy=policy.default)
    try:
        out = [f"{k}: {v}" for k, v in msg.items()
               if k.lower() not in ("mime-version", "content-type", "content-transfer-encoding")]
        for part in msg.walk():
            if part.is_multipart():
                continue
            kind, name = part.get_content_type(), part.get_filename()
            if part.get_content_maintype() == "text" and not name:
                note = "" if kind == "text/plain" else f"({kind})\n"
                out.append(f"\n{note}{part.get_content()}")
            else:
                size = len(part.get_payload(decode=True) or b"")
                out.append(f"\nAttachment: {name or 'without a name'} ({kind}, {size} bytes)")
        return "\n".join(out)
    except Exception:  # noqa: BLE001 - not a mail Python can read: shown as it is
        return data.decode("utf-8", "replace")


# Returns: Mail ``mid`` of the account in a few words (who, what, when, its beginning).
def _mail_named(ctx, mid: str) -> str:
    doc = _read(ctx, GMAIL, f"{MINE[GMAIL]}messages/{urllib.parse.quote(mid, safe='')}",
                "format=metadata")
    heads = {str(h.get("name")).lower(): h.get("value")
             for h in (doc.get("payload") or {}).get("headers") or [] if isinstance(h, dict)}
    lines = [f"{n}: {heads[n.lower()]}" for n in ("From", "To", "Subject", "Date")
             if heads.get(n.lower())]
    return "\n".join([*lines, str(doc.get("snippet") or "")]).strip() or f"ID: {mid}"


# Returns: The raw mail of draft ``did``, "" when Google does not give it.
def _draft(ctx, did: str) -> str:
    doc = _read(ctx, GMAIL, f"{MINE[GMAIL]}drafts/{urllib.parse.quote(did, safe='')}", "format=raw")
    return str((doc.get("message") or {}).get("raw") or "")


# Returns: ``doc`` a line a part, every word of it.
def lines(doc) -> str:
    return "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}"
                     for k, v in doc.items()) if isinstance(doc, dict) else \
        json.dumps(doc, ensure_ascii=False)


# Returns: Event ``path`` of the account as the person would know it.
def _event(ctx, path: str) -> str:
    doc = _read(ctx, CALENDAR, path)
    kept = {k: doc[k] for k in ("summary", "start", "end", "location", "attendees", "recurrence",
                                "description") if doc.get(k)}
    return lines(kept) or path


# Returns: What a change (``method`` ``host`` ``path`` ``query`` ``doc``) is, for its question:
#   {"head": what jcode wants to do, "body": exactly with what, "yes": its button, "kind": what the
#   person may allow for the rest of the run ("" for what is asked each time), "draft": the raw
#   mail of the draft it sends}.
def change(ctx, method: str, host: str, path: str, query: dict, doc) -> dict:
    from harness.ui.words import tr

    at, body = path.removeprefix(MINE[host]), doc if isinstance(doc, dict) else {}
    parts = [urllib.parse.unquote(p) for p in at.split("/")]
    allow, plain = tr("Allow it"), {"yes": tr("Allow it"), "kind": "", "draft": ""}

    # Returns: ``kind``, or "" for a change that is not like the others of it: its address says more
    #   than jcode's own tools ever do, or one of ``events`` has guests, who see it too.
    def usual(kind: str, *events: dict) -> str:
        plainly = set(query) <= PLAIN and query.get("sendUpdates", "none") == "none"
        return kind if plainly and not any(
            "attendees" in e or any("_" in k for k in e) for e in events) else ""
    known = doc is None or isinstance(doc, dict)
    if host == GMAIL and known:
        message = body.get("message") if isinstance(body.get("message"), dict) else body
        extra = {k: v for k, v in {**body, **message}.items() if k not in ("raw", "message", "id")}
        written = "\n".join(x for x in (mail(message.get("raw") or ""), lines(extra)) if x)
        if (method, at) == ("POST", "messages/send"):
            return {**plain, "head": tr("jcode wants to send this email from your Gmail:"),
                    "body": written, "yes": tr("Send it")}
        if (method, at) == ("POST", "drafts/send") and "raw" not in message:
            raw = _draft(ctx, str(body.get("id") or ""))
            return {**plain, "head": tr("jcode wants to send this email from your Gmail:"),
                    "body": mail(raw) if raw else lines(body), "yes": tr("Send it"), "draft": raw}
        if (method, at) == ("POST", "drafts"):
            return {**plain, "head": tr("jcode wants to keep this draft in your Gmail (it is not "
                                        "sent):"), "body": written, "kind": usual("draft")}
        if method == "PUT" and parts[0] == "drafts" and len(parts) == 2:
            # (It takes the place of a draft that may be the person's own: asked each time.)
            old = _draft(ctx, parts[1])
            return {**plain, "head": tr("jcode wants to keep this draft in your Gmail (it is not "
                                        "sent):"),
                    "body": written + "\n\n" + tr("It takes the place of this draft:") + "\n"
                    + (mail(old) if old else parts[1])}
        if method == "DELETE" and parts[0] == "drafts" and len(parts) == 2:
            raw = _draft(ctx, parts[1])
            return {**plain, "head": tr("jcode wants to delete this draft from your Gmail for good:"),
                    "body": mail(raw) if raw else at}
        if method == "POST" and parts[0] == "messages" and parts[2:] == ["trash"]:
            return {**plain, "head": tr("jcode wants to move this email to your Gmail's trash:"),
                    "body": _mail_named(ctx, parts[1]), "kind": usual("trash")}
        if method == "POST" and parts[0] == "messages" and parts[2:] == ["modify"]:
            names = {x.get("id"): x.get("name") for x in _read(
                ctx, GMAIL, MINE[GMAIL] + "labels").get("labels") or [] if isinstance(x, dict)}

            def named(key: str) -> str:
                return ", ".join(str(names.get(i) or i) for i in body.get(key) or []) or "-"
            return {**plain, "head": tr("jcode wants to change the labels of this email. Added: "
                                        "{added}. Taken off: {removed}.",
                                        added=named("addLabelIds"), removed=named("removeLabelIds")),
                    "body": "\n".join(x for x in (_mail_named(ctx, parts[1]), lines(
                        {k: v for k, v in body.items() if k not in LABELS})) if x),
                    # (A mail given the label TRASH or SPAM is thrown away, not filed.)
                    "kind": usual("labels") if set(body) <= LABELS and all(
                        isinstance(v, list) for v in body.values()) and not {"TRASH", "SPAM"} &
                    {str(i).upper() for i in body.get("addLabelIds") or []} else ""}
    elif known and parts[0] == "calendars" and len(parts) in (3, 4) and parts[2] == "events":
        calendar = parts[1]
        mails = query.get("sendUpdates", "none") not in ("none", "false") \
            or query.get("sendNotifications", "false") != "false"
        told = "\n\n" + tr("Google emails its guests about it.") if mails else ""
        more = {k: v for k, v in query.items() if k not in ("sendUpdates", "text")}
        if method == "POST" and parts[3:] in ([], ["quickAdd"]):
            head = tr("jcode wants to add this to your calendar {calendar}:", calendar=calendar)
            new = str(query.get("text") or "") if parts[3:] == ["quickAdd"] else lines(body)
            return {"head": head, "yes": allow, "draft": "",
                    "kind": usual(f"add to {calendar}", body),
                    "body": "\n".join(x for x in (new, lines(more)) if x) + told}
        if method in ("PATCH", "PUT") and len(parts) == 4:
            return {"head": tr("jcode wants to change this event in your calendar {calendar}:",
                               calendar=calendar), "yes": allow, "draft": "",
                    "kind": usual(f"change in {calendar}", body, _read(ctx, CALENDAR, path)),
                    "body": _event(ctx, path) + "\n\n" + tr("What it changes:") + "\n"
                    + "\n".join(x for x in (lines(body), lines(more)) if x) + told}
        if method == "DELETE" and len(parts) == 4:
            return {"head": tr("jcode wants to delete this event from your calendar {calendar}:",
                               calendar=calendar), "yes": allow, "kind": "", "draft": "",
                    "body": _event(ctx, path) + told}
    words = f"{method} {host}{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
    return {**plain, "head": tr("jcode wants to do this in your Google account:"),
            "body": f"{words}\n{lines(doc) if doc else ''}".strip()}


# Asks the person whether ``what`` (change's) may be done.
# Returns: "" when it may, else why not.
def _allowed(ctx, what: dict) -> str:
    from harness.ui.words import tr

    with _LOCK:
        allowed = _ALLOWED.setdefault(str(ctx.folder), set())
    if what["kind"] and what["kind"] in allowed:
        asking.keep(ctx, RECORD, {"asked": what["head"], "with": what["body"],
                                  "decision": "yes, for this run"})
        return ""
    choices = [what["yes"], *([tr("Allow all like this for this run")] if what["kind"] else []),
               tr("Don't allow it")]
    n, why = asking.show(ctx, what["head"], what["body"], choices)
    yes = n is not None and n < len(choices) - 1
    asking.keep(ctx, RECORD, {"asked": what["head"], "with": what["body"], "decision":
                              "unanswered" if n is None else "yes" if yes else "no"})
    if yes and n == 1:
        allowed.add(what["kind"])
    if yes:
        return ""
    return f"The person did not answer ({why}): nothing was done." if n is None else \
        "The person did not allow it: nothing was done."


# Does one request of jcode's to Google ({"method", "url", "body"}) for the run of ``ctx``.
# Returns: {"sent", "text"}: Google's answer as JSON ({"status", "type", "body": base64}).
def ask_google(req: dict, ctx) -> dict:
    def answer(status: int, kind: str, said: bytes) -> dict:
        return {"sent": status < 400, "text": json.dumps(
            {"status": status, "type": kind, "body": base64.b64encode(said).decode()})}

    # (As Google itself says an error, which jcode's tools pass on.)
    def refused(status: int, why: str) -> dict:
        return answer(status, "application/json", json.dumps(
            {"error": {"code": status, "message": why}}).encode())

    try:
        req = asking.request(req, ctx)
        if req is None:
            return {"sent": True, "text": ""}
        method, url, body = str(req.get("method") or ""), str(req.get("url") or ""), req.get("body")
        u = urllib.parse.urlsplit(url)
        host, path = u.hostname or "", u.path
        clear = urllib.parse.unquote(urllib.parse.unquote(path))
        if u.scheme != "https" or u.netloc != host or host not in MINE or \
                not path.startswith(MINE[host]) or ".." in clear.split("/") or \
                re.search(r"[\s\\]", clear) or not re.fullmatch(r"GET|POST|PUT|PATCH|DELETE", method):
            return refused(403, "Haskap reaches the person's Gmail and Google Calendar here, and "
                                "nothing else of their account.")
        asks = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
        # (One that says a thing twice, or uses Google's own switches ("$..."), could be read here
        # in one way and by Google in another.)
        if any(k.startswith("$") for k, _v in asks) or \
                (method != "GET" and len({k for k, _v in asks}) != len(asks)):
            return refused(400, "Say each part of the address once, and none beginning with $.")
        if method not in ("POST", "PUT", "PATCH"):
            body = None
        if method != "GET":
            # (Sent as it was read here, so what the person is shown is what Google gets.)
            doc = json.loads(body) if body else None
            body = None if doc is None else json.dumps(doc)
            what = change(ctx, method, host, path, dict(asks), doc)
            why = _allowed(ctx, what)
            if why:
                return refused(403, why)
            # The draft the person read is the one that is sent.
            if what["draft"] and _draft(ctx, str((doc or {}).get("id") or "")) != what["draft"]:
                return refused(409, "That draft was changed while the person read it: nothing was "
                                    "sent. Look at it again.")
        return answer(*_google(ctx, method, url, body or None))
    except ConnectionError as exc:
        return refused(503, str(exc))
    except ValueError as exc:
        return refused(400, f"Haskap could not read that request ({exc})")
