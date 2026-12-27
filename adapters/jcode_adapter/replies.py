# adapters/jcode_adapter/replies.py
# Purpose: What the person writes to jcode's ambient mode (ambient.py) in Telegram, in Discord or by
#   email, as jcode's own channels take replies (crates/jcode-app-core/src/channel.rs,
#   crates/jcode-notify-email): Haskap reads them on this computer and hands their words to the agent of
#   the project they are about, first in a cycle that starts at once, or right after the one that goes on.
#   Off for everyone while opening Haskap from another device is (harness.runtime.remote_access.offered):
#   then nothing here asks any service anything, keeps anything or takes any words.
#   Whose words are taken, and nothing else ever answers a message:
#   * Telegram: a message in the connected chat, from the account whose id that chat has (a private
#     chat's id is the person's own), or whose id the person gave for a group. Never by a name;
#   * Discord: a message in the connected channel, from the account whose id the person gave. Without
#     that id Discord is not read: everyone in a channel can write there;
#   * email: an answer to an email of jcode's, that holds the word Haskap put into that email alone (128
#     random bits, in its Message-ID, good for one answer). Only who was sent it can know it. The address
#     an email says it is from proves nothing; it must be the person's as well. An automatic answer
#     (out of office) is none. The mailbox is only read: nothing in it is changed or marked.
#   They are words to the agent, as a task is: never an answer to a question Haskap asks the person
#   (a permission, their account, browser or computer), which is given in Haskap alone.
# Used by: adapters/jcode_adapter/ambient.py, runner.py (home_listen, for harness.entries.listening),
#   sender.py, tests/entries/test_jcode_replies.py.

from __future__ import annotations

import contextlib
import email
import email.policy
import email.utils
import hashlib
import json
import re
import secrets
import time
import types
from html.parser import HTMLParser
from pathlib import Path

from adapters.jcode_adapter import ambient, wakes

# What it keeps, in wakes.FOLDER: {"words": [{"id", "project", "text", "via", "at", "given"}] (not yet
# done), "ways": {account: {"key" (whose place it is), where it has read to, "error"}}, "sent":
# {account: {a message's id: the project it was about}}, "last": {account: that of its newest}}.
FILE = "replies.json"
# How often each is asked for what is new, in seconds, and how many sent messages are kept.
EVERY = {ambient.TELEGRAM: 5.0, ambient.DISCORD: 5.0, ambient.EMAIL: 60.0}
SENT = 500
# What an email's Message-ID holds around its word (jcode's own, with a name of Haskap's).
MARK = "@jcode.haskap"
_WORD = re.compile(r"<ambient-([0-9a-f]{32})@jcode\.haskap>")
# The line an email program puts before what it quotes, which it may have broken into up to three.
_INTRODUCED = re.compile(r"^\s*On [^\n]{6,}(\n(?!\s*On )[^\n]+){0,2}(?<=wrote:)\s*$", re.MULTILINE)
# The longest email read, in bytes.
LONGEST = 1024 * 1024
_ASKED: dict[tuple[str, str], float] = {}


# Returns: Whether any of it is on.
def offered() -> bool:
    from harness.runtime import remote_access

    return remote_access.offered()


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


def _read(kept: Path) -> dict:
    from adapters.jcode_adapter.runner import _read

    doc = wakes._json(_read(Path(kept) / wakes.FOLDER / FILE))
    return {"words": [w for w in doc.get("words") or [] if isinstance(w, dict)],
            **{k: doc.get(k) if isinstance(doc.get(k), dict) else {} for k in ("ways", "sent", "last")}}


# Holds what it keeps, and saves it when it was changed.
@contextlib.contextmanager
def _held(kept: Path):
    folder = Path(kept) / wakes.FOLDER
    with wakes._locked(folder):
        doc = _read(kept)
        was = json.dumps(doc)
        yield doc
        if json.dumps(doc) != was:
            wakes._save(folder / FILE, doc)


# ---- The words, from the person to a cycle -----------------------------------------------------


# Returns: When the first words for project ``key`` came that no cycle has been given, or None.
def waiting(kept: Path, key: str) -> float | None:
    if not offered():
        return None
    return min((float(w.get("at") or 0) for w in _read(kept)["words"]
                if w.get("project") == key and not w.get("given")), default=None)


# Returns: ``row`` as jcode keeps what the person wrote to it (ambient/directives.rs).
def _directive(row: dict) -> dict:
    return {"id": str(row["id"]), "text": str(row["text"]), "received_at": ambient._iso(float(row["at"])),
            "in_reply_to_cycle": str(row["via"]), "consumed": False}


# Gives a cycle the words for project ``key`` that no cycle has done; ``fresh``: only those none has been
# given. Returns: Them, as jcode's directives.
def give(kept: Path, key: str, fresh: bool = False) -> list[dict]:
    if not offered():
        return []
    with _held(kept) as doc:
        rows = [w for w in doc["words"] if w.get("project") == key and not (fresh and w.get("given"))]
        for w in rows:
            w["given"] = True
        return [_directive(w) for w in rows]


# Drops the words its agent has read: those marked so in ``directives``, a cycle's own file.
def done(kept: Path, directives) -> None:
    read = {str(d.get("id")) for d in directives or () if isinstance(d, dict) and d.get("consumed") is True}
    if read and (Path(kept) / wakes.FOLDER / FILE).exists():
        with _held(kept) as doc:
            doc["words"] = [w for w in doc["words"] if w.get("id") not in read]


# What a cycle that goes on is told the person wrote meanwhile (sender jcode-replies).
# Returns: {"sent", "text": jcode's directives, as JSON}; only for a cycle of the ambient mode.
def for_cycle(_req: dict, ctx) -> dict:
    from adapters.jcode_adapter.runner import _read as read_file
    from adapters.jcode_adapter.runner import kept_root

    if not offered():
        return {"sent": False, "text": "nothing is read"}
    kept, at = kept_root(ctx), Path(ctx.folder).resolve()
    for path in (Path(kept) / wakes.FOLDER / "runs").glob("*.json"):
        note = wakes._json(read_file(path))
        if note.get("cycle") and not note.get("over") \
                and at.is_relative_to(Path(str(note.get("scratch"))).resolve()):
            return {"sent": True, "text": json.dumps(give(kept, str(note["cycle"]), True))}
    return {"sent": False, "text": "this run is no cycle of its ambient mode"}


# ---- Which project a message is about ----------------------------------------------------------


# Returns: What ``ref`` is kept as: a word of an email is never kept itself.
def _ref(way: str, ref: str) -> str:
    return _digest(ref) if way == ambient.EMAIL else ref


# Notes that the messages ``refs`` that went by ``way`` are about project ``key``.
def sent(kept: Path, way: str, key: str, refs) -> None:
    refs = [str(r) for r in refs or () if r]
    if not refs or not offered():
        return
    with _held(kept) as doc:
        rows = doc["sent"].setdefault(way, {})
        rows.update({_ref(way, r): key for r in refs})
        doc["sent"][way] = dict(list(rows.items())[-SENT:])
        doc["last"][way] = key


# Returns: A word for one email, the only thing that lets an answer to it be taken.
def word() -> str:
    return secrets.token_hex(16)


# Returns: (The project words that came by ``way`` are for, "" for none; its name): the one the message they
#   answer was about, else the one jcode wrote about last there, else the one it did last.
def _project(doc: dict, kept: Path, way: str, ref: str) -> tuple[str, str]:
    on = ambient.watched(kept)
    key = doc["sent"].get(way, {}).get(_ref(way, ref)) if ref else None
    if key is None:
        key = doc["last"].get(way)
        if key not in on:
            key = max(on, key=lambda k: str(on[k].get("last") or on[k].get("since") or ""), default="")
    return (key, str(on[key].get("name") or "")) if key in on else ("", "")


# ---- Reading each service ----------------------------------------------------------------------


# Returns: The JSON a service answers, asked with ``data`` when given.
# Errors: OSError, whose words never hold the address, which may hold a key; ValueError.
def _asked(url: str, headers: dict[str, str], data: dict | None = None):
    import urllib.error
    import urllib.request

    from harness.runtime.egress_guard import urlopen

    if not offered():
        raise OSError("it is off")
    req = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode(),
                                 headers={**headers, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=20, redirects=False) as r:
            return json.loads(r.read(8 * LONGEST))
    except urllib.error.HTTPError as exc:
        raise OSError(f"it answered {exc.code}") from None
    except urllib.error.URLError as exc:
        raise OSError(f"it could not be reached ({type(exc.reason).__name__})") from None


# Returns: ``value`` as an id of digits, "" for anything else.
def _id(value) -> str:
    text = str(value if value is not None else "").strip()
    return text if re.fullmatch(r"[0-9]{1,32}", text) else ""


# Returns: Whose messages each service's are taken from: {account: the id, or address}; only for what the
#   person connected and gave all of.
def whose(saved: dict[str, str]) -> dict[str, str]:
    from harness.entries import accounts

    out = {ambient.TELEGRAM: _id(saved.get("JCODE_TELEGRAM_USER_ID"))
           or _id(saved.get("JCODE_TELEGRAM_CHAT_ID")),
           ambient.DISCORD: _id(saved.get("JCODE_DISCORD_USER_ID")),
           ambient.EMAIL: saved.get("JCODE_EMAIL_IMAP") and saved.get("JCODE_SMTP_PASSWORD")
           and saved.get("JCODE_EMAIL_TO")}
    return {way: str(who) for way, who in out.items() if who and accounts.connected(way)}


# Returns: [(its id, its text, the message it answers or "")] of what the person wrote to their bot since
#   ``at`` (what is kept of it, changed), from before the first time it is read nothing.
def _telegram(saved: dict, who: str, at: dict) -> list[tuple[str, str, str]]:
    chat = str(saved["JCODE_TELEGRAM_CHAT_ID"]).strip()
    at.setdefault("since", time.time())
    base = f"{ambient.TELEGRAM_API}/bot{ambient._part(saved['JCODE_TELEGRAM_BOT_TOKEN'])}"
    got = _asked(f"{base}/getUpdates", {}, {
        "timeout": 0, "allowed_updates": ["message"], **({"offset": at["next"]} if "next" in at else {})})
    out = []
    for u in got.get("result") or [] if isinstance(got, dict) else ():
        at["next"] = max(int(at.get("next") or 0), int(u["update_id"]) + 1)
        m = u.get("message") or {}
        writer = m.get("from") or {}
        if str((m.get("chat") or {}).get("id")) != chat or str(writer.get("id")) != who \
                or writer.get("is_bot") is not False or m.get("sender_chat") \
                or float(m.get("date") or 0) < at["since"] - 1:
            continue
        out.append((str(m.get("message_id")), str(m.get("text") or "").strip(),
                    str((m.get("reply_to_message") or {}).get("message_id") or "")))
    return out


# The same in the connected Discord channel.
def _discord(saved: dict, who: str, at: dict) -> list[tuple[str, str, str]]:
    channel = str(saved["JCODE_DISCORD_CHANNEL_ID"]).strip()
    first = "after" not in at
    got = _asked(f"{ambient.DISCORD_API}/channels/{ambient._part(channel)}/messages?"
                 + ("limit=1" if first else f"limit=100&after={at['after']}"),
                 ambient.discord_headers(saved))
    rows = sorted((m for m in got if isinstance(m, dict) and _id(m.get("id"))), key=lambda m: int(m["id"])) \
        if isinstance(got, list) else []
    at["after"] = rows[-1]["id"] if rows else at.get("after") or "0"
    out = []
    for m in [] if first else rows:
        writer = m.get("author") or {}
        if str(writer.get("id")) != who or writer.get("bot") or m.get("webhook_id") \
                or str(m.get("channel_id") or channel) != channel or m.get("type") not in (0, 19, None):
            continue
        out.append((m["id"], str(m.get("content") or "").strip(),
                    str((m.get("message_reference") or {}).get("message_id") or "")))
    return out


# The words of a page an email is, without what it quotes.
class _Words(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.said: list[str] = []
        self.quoted = 0

    def handle_starttag(self, tag, attrs):
        if tag == "blockquote" or self.quoted and tag == "div" \
                or tag == "div" and "gmail_quote" in str(dict(attrs).get("class")) or tag in ("style", "script", "head"):
            self.quoted += 1
        elif tag in ("br", "p", "div", "li") and not self.quoted:
            self.said.append("\n")

    def handle_endtag(self, tag):
        if self.quoted and tag in ("blockquote", "div", "style", "script", "head"):
            self.quoted -= 1

    def handle_data(self, data):
        if not self.quoted:
            self.said.append(data)


# Returns: What an answer says, without the email it quotes and its signature (jcode's strip_quoted_reply;
#   a line of the person's own that begins with "On" stays).
def said(text: str) -> str:
    lines, out = text.replace("\r\n", "\n").split("\n"), []
    for n, line in enumerate(lines):
        after = next((x.strip() for x in lines[n + 1:] if x.strip()), "")
        if line.strip().startswith(">") or line.rstrip() == "--" \
                or re.match(r"^\s*(_{10,}|-{3,} ?Original Message ?-{3,})\s*$", line) \
                or line.strip().endswith(":") and after.startswith(">") \
                or _INTRODUCED.match("\n".join(lines[n:n + 3])):
            break
        out.append(line)
    return "\n".join(out).strip()


# Returns: The text of email ``raw`` when it is the person's answer (the word it answers with, what it
#   says), else None. ``to``: the person's address.
def answer(raw: bytes, to: str) -> tuple[str, str] | None:
    m = email.message_from_bytes(raw, policy=email.policy.default)
    words = _WORD.findall(str(m.get("In-Reply-To") or ""))
    # (As it arrived: the parsed header leaves out what it does not understand, such as a second address.)
    senders = email.utils.getaddresses([str(v) for k, v in m.raw_items() if k.lower() == "from"])
    kind = str(m.get("Auto-Submitted") or "no").split(";")[0].strip().lower()
    if len(words) != 1 or [a.lower() for _, a in senders] != [email.utils.parseaddr(to)[1].lower()] \
            or kind != "no" or m.get("X-Autoreply") or m.get("X-Autorespond") \
            or str(m.get("Precedence") or "").strip().lower() in ("bulk", "junk", "list", "auto_reply") \
            or m.get_content_type() == "multipart/report":
        return None
    body = m.get_body(("plain", "html"))
    if body is None:
        return None
    text = str(body.get_content())
    if body.get_content_type() == "text/html":
        page = _Words()
        page.feed(text)
        text = "".join(page.said)
    return words[0], said(text)


# Returns: The connection to the mail server ``where`` (host, or host:port), its certificate checked.
def _mailbox(where: str):
    import imaplib
    import ssl

    host, _, port = where.strip().partition(":")
    return imaplib.IMAP4_SSL(host, int(port or 993), ssl_context=ssl.create_default_context(), timeout=20)


# The same in the mailbox jcode's emails come from, which their answers go to. Read only.
def _email(saved: dict, who: str, at: dict) -> list[tuple[str, str, str]]:
    import imaplib

    if not offered():
        return []
    out = []
    try:
        box = _mailbox(saved["JCODE_EMAIL_IMAP"])
        try:
            box.login(saved["JCODE_EMAIL_FROM"], saved["JCODE_SMTP_PASSWORD"])
            if box.select("INBOX", readonly=True)[0] != "OK":
                raise OSError("it has no inbox")
            made = (box.response("UIDVALIDITY")[1] or [b""])[0] or b""
            if at.get("box") != made.decode():
                # (From now on: an answer to an email of Haskap's is newer than the first look.)
                following = (box.response("UIDNEXT")[1] or [b""])[0] or b"1"
                at["box"], at["next"] = made.decode(), int(following)
                return []
            found = box.uid("SEARCH", f"UID {at['next']}:*", "HEADER", "In-Reply-To", f'"{MARK}"')[1]
            for uid in sorted(int(x) for x in b" ".join(x for x in found if x).split()):
                # (A server says its newest even when that is older than what is asked for.)
                if uid < at["next"]:
                    continue
                got = box.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{LONGEST}>)")[1]
                raw = next((x[1] for x in got if isinstance(x, tuple)), b"")
                at["next"] = uid + 1
                mine = answer(raw, who)
                if mine:
                    out.append((f"{made.decode()}-{uid}", mine[1], mine[0]))
        finally:
            with contextlib.suppress(OSError, imaplib.IMAP4.error):
                box.logout()
    except imaplib.IMAP4.error:
        raise OSError("the mail server did not accept the sign-in or the question") from None
    return out


READ = {ambient.TELEGRAM: _telegram, ambient.DISCORD: _discord, ambient.EMAIL: _email}


# ---- One look at all of them -------------------------------------------------------------------


# Returns: What place ``way`` is read at: another account, chat or mailbox begins anew.
def _place(way: str, saved: dict, who: str) -> str:
    names = {ambient.TELEGRAM: ("JCODE_TELEGRAM_BOT_TOKEN",),
             ambient.DISCORD: ("JCODE_DISCORD_CHANNEL_ID",),
             ambient.EMAIL: ("JCODE_EMAIL_IMAP", "JCODE_EMAIL_FROM")}[way]
    return _digest(*(str(saved.get(n)) for n in names), "" if way == ambient.EMAIL else who)


# Takes what came by ``way``. Returns: (whether an agent has new words, [what to say back, and the project
#   it is about]).
def _take(doc: dict, kept: Path, way: str, came: list) -> tuple[bool, list[tuple[str, str]]]:
    from harness.ui.words import tr

    new, back = False, []
    for mid, text, ref in came:
        if way == ambient.EMAIL and doc["sent"].get(way, {}).get(_ref(way, ref)) is None:
            continue        # (Not a word of Haskap's, or one already answered with.)
        key, name = _project(doc, kept, way, ref)
        if way == ambient.EMAIL:
            doc["sent"][way].pop(_ref(way, ref))
        if not text:
            if way == ambient.DISCORD:
                back.append((tr("Discord gave me no text of that message. Switch on Message Content Intent "
                                "for your bot in Discord's Developer Portal, under Bot."), key))
            continue
        if not key:
            back.append((tr("jcode no longer looks after that project. Turn it on again on jcode's page in "
                            "Haskap."), ""))
            continue
        doc["words"].append({"id": f"dir_{_digest(way, mid)[:16]}", "project": key, "text": text,
                             "via": way.removeprefix("jcode-"), "at": time.time(), "given": False})
        new = True
        back.append((tr("jcode has your words for {project}. It goes on with them as soon as it is free.",
                        project=name) if name else
                     tr("jcode has your words. It goes on with them as soon as it is free."), key))
    return new, back


# Looks once for what the person wrote where they connected jcode, while it looks after a project of theirs.
# Returns: Whether its agent has new words to go on with.
def listen(kept: Path) -> bool:
    from harness.entries import accounts, registry
    from harness.runtime import notifications
    from harness.ui.words import tr

    if not offered() or not ambient.watched(kept):
        return False
    saved = accounts.env_for(registry.get("jcode").manifest)
    new = False
    for way, who in whose(saved).items():
        asked = (str(kept), way)
        if not offered() or time.monotonic() - _ASKED.get(asked, float("-inf")) < EVERY[way]:
            continue
        _ASKED[asked] = time.monotonic()
        place, back = _place(way, saved, who), []
        at = _read(kept)["ways"].get(way)
        at = dict(at) if isinstance(at, dict) and at.get("key") == place else {"key": place}
        wrong, at["error"] = at.get("error") or "", ""
        came = []
        try:
            came = READ[way](saved, who, at)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            at["error"] = str(exc) if isinstance(exc, OSError) else "its answer could not be read"
        # (Where it has read to, and what it read, in one step: neither lost nor taken twice.)
        with _held(kept) as doc:
            doc["ways"][way] = at
            got, back = _take(doc, kept, way, came)
            new |= got
        if at["error"] and at["error"] != wrong:
            notifications.record("failed", tr("jcode cannot read what you write in {service}",
                                              service=accounts.ACCOUNTS[way].name), at["error"], name="jcode")
        # (An email is never answered by itself: two such answers could go on for ever.)
        for text, key in back if way != ambient.EMAIL else ():
            with contextlib.suppress(OSError, ValueError):
                sent(kept, way, key, ambient.WAYS[way](
                    types.SimpleNamespace(emit=lambda e: None), saved, text))
    return new
