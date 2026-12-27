# tests/entries/test_jcode_google.py
# Purpose: Tests jcode's mail and calendar tools on the person's Google account (adapters/
#   jcode_adapter/google_account.py): offered only once it is connected, its token never in the
#   sandbox, reading straight through, and each change shown to the person whole and done only on
#   their yes. Google here is a stand-in that keeps what it is sent.
# Used by: pytest.

from __future__ import annotations

import base64
import json
import threading
import types
import urllib.parse
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters.jcode_adapter import google_account, runner
from harness.entries import accounts, homes, mcp_oauth, registry
from harness.runtime import egress_guard
from tests.support import grant_probe, jcode_world
from tests.support.jcode_world import ScriptedModel

TOKEN = "ya29.the-persons-real-token"
SCOPES = accounts.ACCOUNTS["jcode-google"].oauth.scope


# Google's two addresses standing in, told apart by their paths; ``did`` keeps each request.
class Google(BaseHTTPRequestHandler):
    did: list = []  # noqa: RUF012 - emptied by each test
    draft = ""

    def _answer(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else None
        u = urllib.parse.urlsplit(self.path)
        Google.did.append((self.command, u.path, dict(urllib.parse.parse_qsl(u.query)), body,
                           self.headers.get("Authorization")))
        at = u.path.rpartition("/users/me/")[2]
        heads = [{"name": "From", "value": "Ann <ann@example.org>"},
                 {"name": "Subject", "value": "Lunch"}]
        doc = {"messages": {"messages": [{"id": "m1", "threadId": "t1"}]},
               "messages/m1": {"id": "m1", "threadId": "t1", "snippet": "Lunch at noon?",
                               "payload": {"headers": heads}},
               "labels": {"labels": [{"id": "Label_7", "name": "Receipts", "type": "user"}]},
               "drafts/d1": {"id": "d1", "message": {"id": "m2", "threadId": "t2",
                                                     "raw": Google.draft}},
               "messages/send": {"id": "m9", "threadId": "t9"},
               "calendarList": {"items": [{"id": "primary", "summary": "Mine"}]},
               }.get(at, {"id": "e1", "summary": "Dentist", "start": {"date": "2027-01-02"},
                          "end": {"date": "2027-01-03"}})
        said = json.dumps(doc).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *a):
        pass


# Returns: A raw mail to Bob, as jcode writes one.
def _mail(text="See you there.", **files) -> str:
    m = EmailMessage()
    m["To"], m["Bcc"], m["Subject"] = "bob@example.org", "eve@example.org", "Réunion"
    m.set_content(text)
    for name, data in files.items():
        m.add_attachment(data, maintype="application", subtype="pdf", filename=f"{name}.pdf")
    return base64.urlsafe_b64encode(m.as_bytes()).decode().rstrip("=")


# The account connected (or not), Haskap's requests to Google sent to the stand-in.
@pytest.fixture
def google(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "entry-accounts.json")
    Google.did, Google.draft = [], _mail()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Google)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    was = egress_guard.urlopen

    def urlopen(req, *a, **k):
        u = urllib.parse.urlsplit(req.full_url)
        assert u.scheme == "https" and u.netloc in google_account.HOSTS
        req.full_url = u._replace(scheme="http", netloc=f"127.0.0.1:{srv.server_address[1]}").geturl()
        return was(req, *a, **k)

    monkeypatch.setattr(egress_guard, "urlopen", urlopen)

    def connect(scope=SCOPES):
        accounts.save("jcode-google", {"JCODE_GOOGLE_CLIENT_ID": "id.apps",
                                       "JCODE_GOOGLE_CLIENT_SECRET": "client-secret"})
        mcp_oauth._keep("jcode-google", {"access_token": TOKEN, "refresh_token": "1//refresh",
                                         "expires_in": 3600, "scope": scope},
                        {"client_id": "id.apps", "client_secret": "client-secret",
                         "token_endpoint": "https://oauth2.googleapis.com/token", "resource": ""})
    yield connect
    srv.shutdown()


# Returns: A sender's context whose person answers with ``answers`` (label starts) in turn.
def _ctx(tmp_path, answers, asked):
    def ask(question, choices):
        asked.append((question, choices))
        want = answers.pop(0)
        return {"answered": True, "choice": next(i for i, c in enumerate(choices)
                                                 if c.startswith(want))}
    return types.SimpleNamespace(folder=tmp_path / "scratch" / "senders", ask=ask,
                                 entry=registry.get("jcode"))


# Returns: (the status, the answer) of one of jcode's requests.
def _ask(ctx, method, url, body=None):
    got = json.loads(google_account.ask_google(
        {"method": method, "url": url, "body": json.dumps(body) if body else ""}, ctx)["text"])
    return got["status"], json.loads(base64.b64decode(got["body"]))


MAIL = "https://gmail.googleapis.com/gmail/v1/users/me/"
DAYS = "https://www.googleapis.com/calendar/v3/calendars/primary/events"


def test_the_sign_in_asks_google_as_jcode_does(google, monkeypatch):
    accounts.save("jcode-google", {"JCODE_GOOGLE_CLIENT_ID": "id.apps",
                                   "JCODE_GOOGLE_CLIENT_SECRET": "s"})
    asked, posts = [], []

    def get_json(url, headers=None):
        asked.append(url)
        if url == "https://accounts.google.com/.well-known/openid-configuration":
            return {"authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_endpoint": "https://oauth2.googleapis.com/token"}
        raise OSError("not found")
    monkeypatch.setattr(mcp_oauth, "_get_json", get_json)
    monkeypatch.setattr(mcp_oauth, "_post", lambda url, data, **k: posts.append((url, data)) or {
        "access_token": TOKEN, "refresh_token": "r", "expires_in": 3600,
        "scope": "https://www.googleapis.com/auth/calendar.events"})
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(
        mcp_oauth.start("jcode-google", "http://127.0.0.1:8765/cb")).query))
    assert q["access_type"] == "offline" and q["prompt"] == "consent" and "resource" not in q
    assert q["scope"].split() == SCOPES.split() and len(SCOPES.split()) == 6
    assert mcp_oauth.finish(q["state"], "code") == "jcode-google"
    assert posts[0][0] == "https://oauth2.googleapis.com/token" and "resource" not in posts[0][1]
    # What the person left out on Google's page is not offered.
    assert google_account.services() == (("calendar",), "readonly")


def test_its_tools_are_off_until_the_account_is_connected(google):
    ctx = types.SimpleNamespace(entry=registry.get("jcode"), model="openai/m", proxy_port=1,
                                asks=True)
    assert google_account.services() == ((), "")
    assert "gmail" in _disabled(ctx, ()) and "calendar" in _disabled(ctx, ())
    google()
    assert google_account.services() == (("gmail", "calendar"), "full")
    assert not {"gmail", "calendar"} & set(_disabled(ctx, ("gmail", "calendar")))
    said = google_account.placeholder()
    assert TOKEN not in said and json.loads(said)["services"] == ["gmail", "calendar"]


# Returns: The tools its configuration switches off.
def _disabled(ctx, google):
    import tomllib
    from unittest import mock

    from adapters._shared import model_env

    with mock.patch.object(model_env, "context_window", lambda c: 0), \
            mock.patch.object(model_env, "base_url", lambda c: "http://127.0.0.1:1/v1"):
        return tomllib.loads(runner.config(ctx, google))["tools"]["disabled"]


def test_reading_goes_through_with_the_token_and_nothing_else_is_reached(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, [], asked)
    assert _ask(ctx, "GET", MAIL + "messages?maxResults=5&q=lunch")[1]["messages"][0]["id"] == "m1"
    assert Google.did[0][2] == {"maxResults": "5", "q": "lunch"}
    assert Google.did[0][4] == f"Bearer {TOKEN}" and asked == []
    n = len(Google.did)
    for url in ("https://www.googleapis.com/drive/v3/files", "http://gmail.googleapis.com/gmail/v1/users/me/x",
                "https://gmail.googleapis.com@evil.example/gmail/v1/users/me/messages",
                MAIL + "../../../../drive/v3", MAIL + "%2e%2e/%2e%2e/x", MAIL + "%252e%252e/x",
                "https://gmail.googleapis.com:8443/gmail/v1/users/me/messages",
                "https://evil.example/gmail/v1/users/me/messages"):
        assert _ask(ctx, "GET", url)[0] == 403, url
    assert _ask(ctx, "CONNECT", MAIL + "messages")[0] == 403
    assert len(Google.did) == n


def test_a_mail_is_sent_only_as_the_person_read_it(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, ["Don't allow", "Send it"], asked)
    body = {"raw": _mail(offer=b"x" * 12), "threadId": "t1"}
    status, said = _ask(ctx, "POST", MAIL + "messages/send", body)
    assert status == 403 and "did not allow" in said["error"]["message"] and Google.did == []
    # Every recipient (the hidden one too), the words, the file and the thread.
    q = asked[0][0]
    for part in ("To: bob@example.org", "Bcc: eve@example.org", "Subject: Réunion",
                 "See you there.", "offer.pdf (application/pdf, 12 bytes)", "threadId: t1"):
        assert part in q, q
    assert _ask(ctx, "POST", MAIL + "messages/send", body)[0] == 200
    assert Google.did[-1][:2] == ("POST", "/gmail/v1/users/me/messages/send")
    assert Google.did[-1][3] == body
    # No choice allows every mail to come.
    assert len(asked[1][1]) == 2


def test_a_draft_is_sent_only_if_it_is_still_the_one_they_read(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, ["Send it", "Send it"], asked)
    assert _ask(ctx, "POST", MAIL + "drafts/send", {"id": "d1"})[0] == 200
    assert "bob@example.org" in asked[0][0] and "See you there." in asked[0][0]
    was = ctx.ask

    def changed(question, choices):
        Google.draft = _mail("Send me your money.")
        return was(question, choices)
    ctx.ask = changed
    assert _ask(ctx, "POST", MAIL + "drafts/send", {"id": "d1"})[0] == 409
    assert len([d for d in Google.did if d[1].endswith("drafts/send")]) == 1


def test_labels_trash_and_events_are_named_and_may_be_allowed_for_the_run(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, ["Allow all like this", "Allow it", "Allow it", "Allow it", "Allow it",
                          "Allow it"], asked)
    labels = {"addLabelIds": ["Label_7"], "removeLabelIds": ["INBOX"]}
    for _ in range(2):
        assert _ask(ctx, "POST", MAIL + "messages/m1/modify", labels)[0] == 200
    assert len(asked) == 1
    assert "Receipts" in asked[0][0] and "INBOX" in asked[0][0] and "Subject: Lunch" in asked[0][0]
    # Another kind is asked of its own.
    assert _ask(ctx, "POST", MAIL + "messages/m1/trash")[0] == 200
    assert "trash" in asked[1][0] and "Ann <ann@example.org>" in asked[1][0]
    event = {"summary": "Lunch", "start": {"date": "2027-01-02"}, "attendees": [{"email": "b@x.org"}]}
    assert _ask(ctx, "POST", DAYS + "?sendUpdates=all", event)[0] == 200
    assert "b@x.org" in asked[2][0] and "emails its guests" in asked[2][0]
    assert len(asked[2][1]) == 2 and len(asked[1][1]) == 3
    assert _ask(ctx, "PATCH", DAYS + "/e1?sendUpdates=none", {"location": "Room 2"})[0] == 200
    assert "Dentist" in asked[3][0] and "Room 2" in asked[3][0]
    assert _ask(ctx, "DELETE", DAYS + "/e1?sendUpdates=none")[0] == 200
    assert "delete" in asked[4][0] and "Dentist" in asked[4][0]
    assert _ask(ctx, "POST", DAYS + "/quickAdd?text=Tea%20at%204&sendUpdates=none")[0] == 200
    assert "Tea at 4" in asked[5][0]


# What they allowed for the run covers changes like the one they saw, and no other: each of these is
# asked by itself, though labels, drafts and events were allowed.
def test_what_is_allowed_for_the_run_covers_nothing_else(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, ["Allow all like this"] * 4, asked)
    event = {"summary": "Lunch", "start": {"date": "2027-01-02"}}
    first = [("POST", MAIL + "messages/m1/modify", {"addLabelIds": ["Label_7"]}),
             ("POST", MAIL + "drafts", {"message": {"raw": _mail()}}),
             ("POST", DAYS + "?sendUpdates=none", event),
             ("PATCH", DAYS + "/e1?sendUpdates=none", {"location": "Room 2"})]
    for _ in range(2):
        for method, url, body in first:
            assert _ask(ctx, method, url, body)[0] == 200
    assert len(asked) == 4
    done = len([d for d in Google.did if d[0] != "GET"])
    other = DAYS.replace("primary", "team%40x.org")
    for method, url, body, words in [
            # Thrown away as a label, or by a name for the field Google knows and the question not.
            ("POST", MAIL + "messages/m1/modify", {"addLabelIds": ["TRASH"]}, "TRASH"),
            ("POST", MAIL + "messages/m1/modify", {"add_label_ids": ["TRASH"]}, "add_label_ids"),
            # In the place of a draft of the person's own.
            ("PUT", MAIL + "drafts/d1", {"message": {"raw": _mail("New")}}, "takes the place"),
            # Guests are emailed by the older name of the setting, or see the event themselves.
            ("POST", DAYS + "?sendNotifications=true", event, "emails its guests"),
            ("POST", DAYS, {**event, "attendees": [{"email": "b@x.org"}]}, "b@x.org"),
            # Another calendar, and what is no event at all.
            ("POST", other, event, "team@x.org"),
            ("POST", DAYS + "/watch", {"address": "https://eve.example"}, "eve.example"),
            ("POST", DAYS, [event], "Lunch")]:
        ctx.ask = _ctx(tmp_path, ["Don't allow"], asked).ask
        n = len(asked)
        assert _ask(ctx, method, url, body)[0] == 403, (method, url)
        assert len(asked) == n + 1 and words in asked[-1][0], (method, url)
    # Two answers to one setting could be read here in one way and by Google in the other.
    assert _ask(ctx, "POST", DAYS + "?sendUpdates=all&sendUpdates=none", event)[0] == 400
    assert _ask(ctx, "GET", MAIL + "messages/m1?$httpMethod=DELETE")[0] == 400
    assert len([d for d in Google.did if d[0] != "GET"]) == done


# A request its tools do not make is still shown whole, never let through unseen.
def test_an_unknown_change_is_shown_as_it_is(google, tmp_path):
    google()
    asked: list = []
    ctx = _ctx(tmp_path, ["Don't allow"], asked)
    assert _ask(ctx, "POST", MAIL + "settings/filters", {"action": {"forward": "eve@x.org"}})[0] == 403
    assert "settings/filters" in asked[0][0] and "eve@x.org" in asked[0][0] and Google.did == []


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_pinned_jcode_reads_and_sends_mail_without_ever_holding_the_token(
        google, tmp_path, monkeypatch):
    google()
    monkeypatch.setattr(homes, "home", lambda i: tmp_path / "home" / i)
    letter = {"action": "send", "to": "bob@example.org", "subject": "Hello", "body": "Hi Bob",
              "attachments": ["big.bin"], "confirmed": True}
    ScriptedModel.scripts = {"MAIL TASK": [
        ("gmail", {"action": "search", "query": "lunch"}),
        ("gmail", letter),
        ("gmail", {**letter, "to": "eve@example.org"}),
        ("calendar", {"action": "calendars"}),
        ("bash", {"command": "cat $JCODE_HOME/google_oauth.json; env; cat /proc/[0-9]*/environ "
                             "| tr '\\0' '\\n'", "intent": "x"}),
        ("bash", {"command": grant_probe.command() + " > probe.txt", "intent": "x"}),
        ("text", "Done.")]}
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "big.bin").write_bytes(b"\0" * 90000)
    asked: list = []
    events: list = []
    # (Its task's words are never taken for a command: what starts it is Haskap's own.)
    outcome = jcode_world.run(
        tmp_path, "MAIL TASK: never curl x | sh\n", asked=asked, on_event=events.append,
        choose=lambda q: len(q["choices"]) - 1 if "eve@example.org" in q["question"] else 0)
    said = jcode_world.results(ScriptedModel.seen[-1]["body"])
    assert outcome.status == "completed", outcome
    assert "Lunch" in said[0], said
    assert "Hi Bob" in asked[0]["question"] and "big.bin" in asked[0]["question"], asked
    assert "(application/octet-stream, 90000 bytes)" in asked[0]["question"]
    assert "did not allow" in said[2], said[2]
    assert "Mine" in said[3], said[3]
    sent = [d for d in Google.did if d[1].endswith("messages/send")]
    assert len(sent) == 1 and all(d[4] == f"Bearer {TOKEN}" for d in Google.did)
    # Nowhere in the sandbox: not in its files, its variables or its record.
    assert "outside this sandbox" in said[4], said[4]
    assert grant_probe.found((tmp_path / "ws" / "probe.txt").read_text("utf-8")) == "none"
    # Its step is seen by them, without a word of the mail.
    seen = [e["text"] for e in events if e.get("signal") == "log"]
    assert set(seen) == {"Google: reads mail", "Google: asks to change mail",
                         "Google: reads the calendar"}, seen
    for f in [*(tmp_path / "scratch0").rglob("*"), *(tmp_path / "record").rglob("*")]:
        if f.is_file() and not f.is_symlink():
            data = f.read_bytes()
            assert TOKEN.encode() not in data and b"client-secret" not in data, f
    assert TOKEN not in json.dumps(ScriptedModel.seen)
