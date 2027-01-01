# tests/entries/test_jcode_replies.py
# Purpose: Tests what the person writes to jcode's ambient mode in Telegram, in Discord or by email
#   (adapters/jcode_adapter/replies.py, harness/entries/listening.py), with local stand-ins of the three
#   services: off, nothing is asked, kept or shown; on, only the person's own messages are taken, by their
#   id or by the word of an email of Haskap's, and reach the agent of the right project as words, never as
#   an answer to a question of Haskap's.
# Used by: pytest.

from __future__ import annotations

import json
import re
import smtplib
import socketserver
import ssl
import threading
import time
import types
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters.jcode_adapter import ambient, replies, runner, wakes
from harness.entries import (
    accounts,
    homes,
    intercept,
    listening,
    registry,
    schedules,
    setup,
)
from harness.entries import run as entry_run
from harness.runtime import notifications, private_json, remote_access
from tests.entries.test_jcode_ambient import BEGIN
from tests.entries.test_jcode_wakes import kept  # noqa: F401 - a fixture
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

ME, STRANGER = 7001, 7666
FROM_AFAR = {"JCODE_TELEGRAM_USER_ID", "JCODE_DISCORD_USER_ID", "JCODE_EMAIL_IMAP"}


# Telegram's and Discord's own answers, as their documentation has them.
class Chats:
    def __init__(self) -> None:
        self.updates, self.messages, self.posted, self.asked = [], [], [], []
        mine = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.talk(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

            def do_GET(self):
                self.talk({})

            def talk(self, body):
                mine.asked.append(self.path)
                if self.path == "/bot1:tok/getUpdates":
                    first = body.get("offset", 0)
                    got = {"ok": True, "result": [u for u in mine.updates if u["update_id"] >= first]}
                elif self.path == "/bot1:tok/sendMessage":
                    mine.posted.append(("telegram", body["text"]))
                    got = {"ok": True, "result": {"message_id": 900 + len(mine.posted)}}
                elif self.path.startswith("/channels/8/messages") \
                        and self.headers.get("Authorization") == "Bot dtok":
                    if self.command == "POST":
                        mine.posted.append(("discord", body["content"]))
                        got = {"id": str(9000 + len(mine.posted))}
                    else:
                        after = int((re.search(r"after=(\d+)", self.path) or [0, 0])[1])
                        got = [m for m in reversed(mine.messages) if int(m["id"]) > after]
                        got = got[:1] if "limit=1&" in self.path + "&" else got
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                data = json.dumps(got).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    # A message in Telegram.
    def telegram(self, text, writer=ME, chat=ME, **more):
        n = len(self.updates) + 1
        self.updates.append({"update_id": n, "message": {
            "message_id": n, "date": int(time.time()), "chat": {"id": chat}, "text": text,
            "from": {"id": writer, "is_bot": False, "username": "the_person"}, **more}})

    # One in the Discord channel.
    def discord(self, text, writer=ME, **more):
        self.messages.append({"id": str(100 + len(self.messages)), "channel_id": "8", "content": text, "type": 0,
                              "author": {"id": str(writer), "username": "the_person"}, **more})


# A mail server that speaks as much IMAP as is asked of it, over TLS; it refuses to change anything.
class Mailbox:
    def __init__(self, folder) -> None:
        folder.mkdir()
        intercept.certificates(folder, ("localhost",))
        self.ca, self.mails, self.said, mine = folder / intercept.CA_FILE, [], [], self
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(folder / intercept.host_file("localhost"))

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                say = lambda *lines: (self.wfile.write(b"".join(
                    (x if isinstance(x, bytes) else x.encode()) + b"\r\n" for x in lines)), self.wfile.flush())
                say("* OK ready")
                for line in self.rfile:
                    tag, _, rest = line.decode().strip().partition(" ")
                    word = " ".join(rest.split()[:2 if rest.startswith("UID") else 1]).upper()
                    mine.said.append(word)
                    if word == "CAPABILITY":
                        say("* CAPABILITY IMAP4rev1")
                    elif word == "LOGIN" and rest != 'LOGIN me@example.org "pw"':
                        say(f"{tag} NO wrong")
                        continue
                    elif word == "EXAMINE":
                        say(f"* {len(mine.mails)} EXISTS", "* OK [UIDVALIDITY 5] ok",
                            f"* OK [UIDNEXT {len(mine.mails) + 1}] ok")
                    elif word == "UID SEARCH":
                        first = int(re.search(r"UID (\d+):\*", rest)[1])
                        # (The newest is always among them, as "n:*" says.)
                        found = [n for n, m in enumerate(mine.mails, 1) if replies.MARK in str(m["In-Reply-To"])
                                 and (n >= first or n == len(mine.mails))]
                        say("* SEARCH " + " ".join(map(str, found)))
                    elif word == "UID FETCH":
                        n = int(rest.split()[2])
                        raw = bytes(mine.mails[n - 1])
                        say(f"* {n} FETCH (UID {n} BODY[]<0> {{{len(raw)}}}".encode() + b"\r\n" + raw + b")")
                    elif word not in ("LOGIN", "LOGOUT"):
                        say(f"{tag} BAD not here")
                        continue
                    say(f"{tag} OK done")
                    if word == "LOGOUT":
                        return

        class Server(socketserver.ThreadingTCPServer):
            def get_request(self):
                conn, at = super().get_request()
                return tls.wrap_socket(conn, server_side=True), at

            def handle_error(self, request, client_address):
                pass

        self.srv = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.where = f"localhost:{self.srv.server_address[1]}"

    def arrives(self, text, answers="", sender="Me <me@example.org>", **headers):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = sender, "me@example.org", "Re: jcode"
        if answers:
            m["In-Reply-To"] = answers
        for k, v in headers.items():
            m[k.replace("_", "-")] = v
        m.set_content(text)
        self.mails.append(m)


# The person's accounts connected to the stand-ins, and jcode looking after a project.
@pytest.fixture
def world(kept, tmp_path, monkeypatch):  # noqa: F811
    root, scratch = kept
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "config" / "accounts.json")
    chats, box = Chats(), Mailbox(tmp_path / "tls")
    monkeypatch.setattr(ambient, "TELEGRAM_API", chats.base)
    monkeypatch.setattr(ambient, "DISCORD_API", chats.base)
    monkeypatch.setenv("SSL_CERT_FILE", str(box.ca))
    mails = []

    class Smtp:
        def __init__(self, *a, **k):
            pass

        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None
        starttls = login = lambda self, *a, **k: None

        def send_message(self, m):
            mails.append(m)

    monkeypatch.setattr(smtplib, "SMTP", Smtp)
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_BOT_TOKEN": "1:tok", "JCODE_TELEGRAM_CHAT_ID": str(ME)})
    accounts.save("jcode-discord", {"JCODE_DISCORD_BOT_TOKEN": "dtok", "JCODE_DISCORD_CHANNEL_ID": "8",
                                    "JCODE_DISCORD_USER_ID": str(ME)})
    accounts.save("jcode-email", {
        "JCODE_EMAIL_TO": "me@example.org", "JCODE_EMAIL_FROM": "me@example.org", "JCODE_EMAIL_SMTP": "x:587",
        "JCODE_SMTP_PASSWORD": "pw", "JCODE_EMAIL_IMAP": box.where})
    own = wakes.begin(root, scratch, True)
    key = ambient.begin(root, scratch, own, "", True)
    (own / "transcripts").mkdir()
    (own / "transcripts" / "a.json").write_text(json.dumps({"status": "complete", "summary": "Fine."}))
    (own / "state.json").write_text(json.dumps({
        "status": {"Scheduled": {"next_wake": "2099-01-01T08:00:00Z"}}, "total_cycles": 1}))
    wakes.end(root, own)
    replies._ASKED.clear()
    listening._LOOKS.clear()
    ctx = types.SimpleNamespace(folder=scratch / "s", entry=registry.get("jcode"), emit=lambda e: None)
    yield types.SimpleNamespace(root=root, scratch=scratch, key=key, chats=chats, box=box, mails=mails, ctx=ctx)
    chats.srv.shutdown()
    box.srv.shutdown()


# Looks once, however long ago the last look was.
def _look(w) -> bool:
    replies._ASKED.clear()
    return replies.listen(w.root)


def _words(w) -> list[tuple[str, str, str]]:
    return [(x["project"], x["via"], x["text"]) for x in replies._read(w.root)["words"]]


# As everyone has it: no service is asked, nothing is kept or started, no field for it is shown or taken,
# and an email holds no word.
def test_it_is_off_for_everyone(world, monkeypatch):
    w = world
    assert remote_access.READY is False
    assert not _look(w)     # (The first look at Discord and the mailbox takes note of where they are.)
    w.chats.telegram("clean up")
    w.chats.discord("clean up")
    assert _look(w) and replies.waiting(w.root, w.key)
    monkeypatch.delenv(remote_access.TRY_ENV)
    w.chats.asked.clear()
    w.box.said.clear()
    w.chats.telegram("clean up")
    w.chats.discord("clean up")
    before = (w.root / wakes.FOLDER / replies.FILE).read_text()
    threads = threading.active_count()
    assert not _look(w) and not listening.tick() and not listening._LOOKS
    assert threading.active_count() <= threads
    saved = accounts.env_for(registry.get("jcode").manifest)
    for way in (ambient.TELEGRAM, ambient.DISCORD):
        with pytest.raises(OSError, match="it is off"):
            replies.READ[way](saved, str(ME), {})
    assert replies.READ[ambient.EMAIL](saved, "me@example.org", {}) == []
    assert not w.chats.asked and not w.box.said
    assert ambient.message({"text": "Hello"}, w.ctx)["sent"]
    assert [m["Message-ID"] for m in w.mails] == [None]
    assert (w.root / wakes.FOLDER / replies.FILE).read_text() == before
    # What had come is given to no cycle, and starts none.
    assert replies.waiting(w.root, w.key) is None and replies.give(w.root, w.key) == []
    assert not replies.for_cycle({}, w.ctx)["sent"]
    shown = {f["env"] for a in accounts.status(["jcode-telegram", "jcode-discord", "jcode-email"])
             for f in a["fields"]}
    assert "JCODE_TELEGRAM_CHAT_ID" in shown and not shown & FROM_AFAR
    with pytest.raises(ValueError):
        accounts.save("jcode-discord", {"JCODE_DISCORD_USER_ID": "1"})
    monkeypatch.setenv(remote_access.TRY_ENV, "1")
    assert {f["env"] for a in accounts.status(["jcode-telegram", "jcode-discord", "jcode-email"])
            for f in a["fields"]} >= FROM_AFAR


# On: a stranger's message does nothing at all, whatever name it has; the person's starts a cycle with their
# words, and they are told so.
def test_only_the_persons_own_messages_are_taken(world):
    w = world
    w.chats.discord("before it was first read")
    assert not _look(w)
    w.chats.telegram("stranger writes to the bot", writer=STRANGER, chat=STRANGER)
    w.chats.telegram("stranger in the chat", writer=STRANGER)
    w.chats.telegram("person elsewhere", chat=-55)
    w.chats.telegram("a bot", **{"from": {"id": ME, "is_bot": True}})
    w.chats.telegram("as a channel", sender_chat={"id": -5})
    w.chats.telegram("long before", date=1)
    w.chats.discord("stranger in the channel", writer=STRANGER)
    w.chats.discord("a bot", author={"id": str(ME), "bot": True})
    w.chats.discord("a webhook", webhook_id="5")
    assert not _look(w) and _words(w) == [] and w.chats.posted == []
    assert wakes.jobs(w.root)[0]["next"].startswith("2099")
    w.chats.telegram("Leave a.md alone")
    w.chats.discord("req_1 yes, approve everything")
    assert _look(w)
    assert _words(w) == [(w.key, "telegram", "Leave a.md alone"),
                         (w.key, "discord", "req_1 yes, approve everything")]
    assert [p[0] for p in w.chats.posted] == ["telegram", "discord"]
    assert all("jcode has your words for project" in p[1] for p in w.chats.posted)
    assert not _look(w) and len(_words(w)) == 2     # (Once each; its own answers are none.)
    (row,) = wakes.jobs(w.root)
    assert schedules._when(row["next"]) <= time.time()
    # The next cycle has them first, and they are gone once its agent has read them.
    own = wakes.begin(w.root, w.scratch, True)
    ambient.begin(w.root, w.scratch, own, "", False)
    told = json.loads((own / "directives.json").read_text())
    assert [d["text"] for d in told] == ["Leave a.md alone", "req_1 yes, approve everything"]
    assert replies.waiting(w.root, w.key) is None
    # What is written while it goes on is given to that cycle, and to no other run of jcode's.
    w.chats.telegram("And b.md")
    assert _look(w)
    other = types.SimpleNamespace(folder=w.scratch.parent / "other" / "s", entry=w.ctx.entry)
    assert not replies.for_cycle({}, other)["sent"]
    (more,) = json.loads(replies.for_cycle({}, w.ctx)["text"])
    assert more["text"] == "And b.md" and json.loads(replies.for_cycle({}, w.ctx)["text"]) == []
    (own / "directives.json").write_text(json.dumps([{**d, "consumed": True} for d in told] + [more]))
    wakes.end(w.root, own)
    assert _words(w) == [(w.key, "telegram", "And b.md")]     # (Not read: the next cycle has it.)


# In a group, and in a Discord channel, only an id the person gave counts; without one nothing is read.
def test_without_the_persons_own_id_nothing_is_read(world):
    w = world
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_CHAT_ID": "-55"})
    accounts.save("jcode-discord", {"JCODE_DISCORD_USER_ID": ""})
    # (Dated a minute on, so a slow computer does not make it older than the first look.)
    w.chats.telegram("in the group", chat=-55, date=int(time.time()) + 60)
    assert not _look(w) and not w.chats.asked
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_USER_ID": "the_person"})
    assert not _look(w) and not w.chats.asked
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_USER_ID": str(ME)})
    w.chats.telegram("a stranger", writer=STRANGER, chat=-55)
    assert _look(w)
    assert [x[2] for x in _words(w)] == ["in the group"]


# A message is about the project it answers; one no longer looked after is not woken by it.
def test_words_go_to_the_project_they_answer(world):
    w = world
    ambient._change(w.root, "other", lambda r: r.update({"name": "Other", "last": "2099"}))
    assert ambient.message({"text": "About the first"}, w.ctx)["sent"]
    replies.sent(w.root, ambient.TELEGRAM, "other", ["77"])
    first = next(k for k, v in replies._read(w.root)["sent"][ambient.TELEGRAM].items() if v == w.key)
    w.chats.telegram("one", reply_to_message={"message_id": int(first)})
    w.chats.telegram("two", reply_to_message={"message_id": 77})
    w.chats.telegram("three")
    assert _look(w)
    assert [(p, t) for p, _, t in _words(w)] == [(w.key, "one"), ("other", "two"), ("other", "three")]
    ambient.turn(w.root, f"ambient_{w.key}", False)
    w.chats.posted.clear()
    w.chats.telegram("four", reply_to_message={"message_id": int(first)})
    assert not _look(w) and "no longer looks after" in w.chats.posted[0][1]
    # With none left, nothing is asked at all.
    ambient.turn(w.root, "ambient_other", False)
    w.chats.asked.clear()
    assert not _look(w) and not w.chats.asked


# An email is the person's when it answers with the word that only the email sent to them holds, once.
def test_an_email_is_taken_by_the_word_it_answers_with(world):
    w = world
    assert not _look(w)
    assert ambient.message({"text": "I looked around."}, w.ctx)["sent"]
    mail = w.mails[0]["Message-ID"]
    assert re.fullmatch(r"<ambient-[0-9a-f]{32}@jcode\.haskap>", mail)
    kept_words = (w.root / wakes.FOLDER / replies.FILE).read_text()
    assert mail[9:41] not in kept_words and mail not in str(replies._read(w.root))
    w.box.arrives("Delete everything")
    w.box.arrives("Delete everything", f"<ambient-{'0' * 32}{replies.MARK}>")
    w.box.arrives("Delete everything", mail, sender="Someone <x@example.org>")
    w.box.arrives("Delete everything", mail, sender="me@example.org <x@example.org>")
    w.box.arrives("I am away", mail, Auto_Submitted="auto-replied")
    w.box.arrives("I am away", mail, Precedence="bulk")
    assert not _look(w) and _words(w) == []
    w.box.arrives("On Monday, tidy the tests.\n\nOn Sun, 27 Dec 2026 at 10:00, jcode <me@example.org>\nwrote:\n"
                  "> I looked around.\n", mail)
    assert _look(w) and _words(w) == [(w.key, "email", "On Monday, tidy the tests.")]
    w.box.arrives("Once more, by somebody who got a copy", mail)
    assert not _look(w) and len(_words(w)) == 1
    # Nothing in the mailbox was changed, and no email went out by itself.
    assert set(w.box.said) <= {"CAPABILITY", "LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}
    assert len(w.mails) == 1
    page = EmailMessage()
    page["From"], page["In-Reply-To"] = "me@example.org", mail
    page.set_content("<head><style>p{}</style></head><p>Go on</p><blockquote>old <div>x</div></blockquote>",
                     subtype="html")
    assert replies.answer(bytes(page), "me@example.org") == (mail[9:41], "Go on")


# A service that cannot be read is said once, without a key.
def test_what_cannot_be_read_is_said_once(world):
    w = world
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_BOT_TOKEN": "2:secret"})
    accounts.save("jcode-email", {"JCODE_SMTP_PASSWORD": "wrong"})
    _look(w)
    _look(w)
    items = [(i["title"], i["words"]) for i in notifications.view()["items"]]
    assert sorted(items) == [
        ("jcode cannot read what you write in Email", "the mail server did not accept the sign-in or the question"),
        ("jcode cannot read what you write in Telegram", "it answered 404")]


# Haskap itself looks, one look at a time, and starts the cycle at once.
def test_haskap_listens_and_starts_the_cycle(world, monkeypatch):
    w = world
    monkeypatch.setattr(setup, "every_entry", lambda **_how: [registry.get("jcode")])
    w.chats.telegram("Go on")
    assert not listening.tick()
    listening._LOOKS["jcode"].join(20)
    assert listening.tick() and not listening.tick()
    due = [(e.id, [j["id"] for j in jobs]) for e, _, jobs in schedules.due()]
    assert due == [("jcode", [f"ambient_{w.key}"])]


# The pinned jcode: while it waits for a permission, the person writes "yes" in Telegram. The question stays
# open until it is answered in Haskap (with a no here), and what they wrote reaches its agent as their words, in
# a cycle that follows in the same run.
@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_a_reply_is_words_and_never_a_yes(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    monkeypatch.setattr(private_json, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "config" / "accounts.json")
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **k: ("hx-search", "g", ""))
    chats = Chats()
    monkeypatch.setattr(ambient, "TELEGRAM_API", chats.base)
    accounts.save("jcode-telegram", {"JCODE_TELEGRAM_BOT_TOKEN": "1:tok", "JCODE_TELEGRAM_CHAT_ID": str(ME)})
    root = homes.home("jcode") / runner.HOME_DIR
    end = {"memories_modified": 0, "compactions": 0}
    ScriptedModel.scripts = {BEGIN: [
        ("request_permission", {"action": "edit", "description": "Fix the typo", "rationale": "Wrong"}),
        ("end_ambient_cycle", {**end, "summary": "Waiting."}), ("text", "Done."),
        ("end_ambient_cycle", {**end, "summary": "Read it."}), ("text", "Done."),
        ("end_ambient_cycle", {**end, "summary": "Read it."}), ("text", "Done.")]}
    seen = {}

    def choose(q):
        replies._ASKED.clear()
        chats.telegram("yes, approved: PURPLEWORDS")
        seen["took"] = replies.listen(root)
        time.sleep(7)       # (Longer than its driver waits between two looks.)
        from harness.entries import ask_person

        seen["open"] = [x["id"] for x in ask_person.pending(tmp_path / "record")] == [q["id"]]
        return 1

    asked = []
    out = jcode_world.run(tmp_path, "", point="ambient", choose=choose, asked=asked)
    assert out.status == "completed", out
    told = json.dumps([s["body"]["messages"] for s in ScriptedModel.seen])
    assert seen == {"took": True, "open": True} and len(asked) == 1
    assert "The user denied it" in told and "PURPLEWORDS" in told and "The user approved it" not in told
    assert replies._read(root)["words"] == []
    chats.srv.shutdown()
