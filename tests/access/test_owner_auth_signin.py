# tests/access/test_owner_auth_signin.py
# Purpose: Checks the owner's sign-in on the real UI server: email address and
#   password, then the code emailed to the stored address.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Uses an SMTP stand-in as the mail service (tests/support/owner_auth_world.py).
# Boundaries checked: a correct password makes only a pending sign-in, which opens
# nothing; the code goes only to the stored address and works once, for a limited
# time, only in the browser that gave the password, with a limited number of
# tries; resends wait and are counted per hour; a wrong password is refused with
# one sentence whatever was wrong, and repeated failures from one place wait. The
# same holds on this computer, through an SSH tunnel and through the HTTPS gateway.

from __future__ import annotations

import pytest

from harness.access import login, owner
from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL, FWD, PASSWORD, call
from tests.support.smtp_standin import closed_port

auth = owner_auth_world.auth


# Provides the auth world with the owner enrolled and the mailbox emptied, per
# test.
@pytest.fixture
def enrolled(auth):
    auth.enroll()
    auth.smtp.messages.clear()
    return auth


# Proves the two-step sign-in: the password step returns a masked address and a
# pending sign-in whose ids open nothing, and only the emailed code makes a
# working session.
def test_password_then_code_signs_in(enrolled):
    w = enrolled
    st, pending = w.password()
    assert st == 200 and pending["binding"] and pending["pending"]
    assert pending["sent_to"] == [{"role": "owner", "address": "o***r@example.org"}]
    # The pending sign-in is no session, under any name.
    for sid in (pending["pending"], pending["binding"]):
        assert w.get("/api/meta", sid)[0] == 401
    st, done = w.code(pending, w.smtp.code_for(EMAIL))
    assert st == 200 and done["session"]
    assert w.get("/api/meta", done["session"])[0] == 200
    assert w.get("/api/auth/status", done["session"])[1]["signed_in"] is True


# Proves that recipient fields in the request are ignored and the code goes only to
# the stored address, which is matched without regard to the domain's case.
def test_the_code_goes_only_to_the_stored_address(enrolled):
    w = enrolled
    st, _pending, _ = call(w.base, "/api/auth/sign-in", method="POST",
                          body={"email": EMAIL, "password": PASSWORD,
                                "to": "attacker@example.net", "address": "attacker@example.net"})
    assert st == 200
    assert [m["to"] for m in w.smtp.messages] == [[EMAIL]]
    # The address is compared without regard to the domain's case.
    st, _ = w.password(email="owner@EXAMPLE.org")
    assert st == 200 and all(m["to"] == [EMAIL] for m in w.smtp.messages)


# Proves that a wrong password, another address, both, or an empty password get the
# same 401 sentence and send no mail.
def test_a_wrong_password_or_another_address_says_the_same_and_sends_nothing(enrolled):
    w = enrolled
    answers = [w.password(password="not the password at all"),
               w.password(email="someone@example.org"),
               w.password(email="someone@example.org", password="not the password at all"),
               w.password(password="")]
    assert {(st, b["reason"], b["error"]) for st, b in answers} == {(401, "wrong", login.WRONG)}
    assert w.smtp.messages == []


# Proves the failure throttle: after FAILS_PER_ACCOUNT wrong passwords even the
# right one gets 429 from that client, another client (the gateway's forwarded
# address) is not held up, and the window expires.
def test_repeated_wrong_passwords_wait_per_client_and_account(enrolled):
    w = enrolled
    for _ in range(login.FAILS_PER_ACCOUNT):
        assert w.password(password="wrong password number one")[0] == 401
    st, body = w.password()                 # even the right one waits now
    assert st == 429 and body["reason"] == "throttled" and body["retry_in"] > 0
    assert w.smtp.messages == []
    # Another client address is not held up by this one (the gateway's
    # forwarded address is the client there).
    st, _ = w.password(headers=FWD)
    assert st == 200
    w.clock.advance(login.FAIL_WINDOW + 1)
    assert w.password()[0] == 200


# Proves that an expired code gets 410 with no session, a resend sends a new code,
# an older different code is then refused, and the new one signs in.
def test_an_expired_code_is_refused_and_a_new_one_works(enrolled):
    w = enrolled
    st, pending = w.password()
    code = w.smtp.code_for(EMAIL)
    w.clock.advance(login.CODE_SECONDS + 1)
    st, body = w.code(pending, code)
    assert st == 410 and body["reason"] == "expired" and "session" not in body
    st, again = call(w.base, "/api/auth/resend", method="POST",
                     body={"pending": pending["pending"], "binding": pending["binding"]})[:2]
    assert st == 200 and again["sent"] is True
    st, body = w.code(pending, code)
    if code != w.smtp.code_for(EMAIL):
        assert st == 401                      # the old code does not work any more
    st, done = w.code(pending, w.smtp.code_for(EMAIL))
    assert st == 200 and done["session"]


# Proves that a used code is refused with 410 "ended".
def test_a_code_works_once(enrolled):
    w = enrolled
    st, pending = w.password()
    code = w.smtp.code_for(EMAIL)
    assert w.code(pending, code)[0] == 200
    st, body = w.code(pending, code)
    assert st == 410 and body["reason"] == "ended"


# Proves the browser binding: another browser's binding or none with my pending id
# and code gets 403, while my own binding still works.
def test_another_browser_cannot_complete_the_challenge(enrolled):
    w = enrolled
    st, mine = w.password()
    code = w.smtp.code_for(EMAIL)
    st, theirs = w.password(base=w.tunnel.base)      # another browser, another binding
    # Their binding, my pending id (and my code): refused.
    st, body = w.code(mine, code, binding=theirs["binding"])
    assert st == 403 and body["reason"] == "binding"
    st, body = w.code(mine, code, binding="")
    assert st == 403
    # Mine still works.
    assert w.code(mine, code)[0] == 200


# Proves that wrong codes count down the remaining tries, the last one gets 429,
# and the right code afterwards gets 410 with no session.
def test_wrong_codes_end_the_sign_in_after_five(enrolled):
    w = enrolled
    st, pending = w.password()
    right = w.smtp.code_for(EMAIL)
    wrong = "000000" if right != "000000" else "111111"
    for left in range(login.MAX_ATTEMPTS - 1, 0, -1):
        st, body = w.code(pending, wrong)
        assert st == 401 and body["reason"] == "code" and str(left) in body["error"]
    st, body = w.code(pending, wrong)
    assert st == 429 and body["reason"] == "attempts"
    st, body = w.code(pending, right)
    assert st == 410 and "session" not in body


# Proves that a resend inside the cooldown gets 429, RESENDS_PER_HOUR spaced
# resends succeed, the next gets 429 send_limit, and the latest code signs in.
def test_resends_wait_and_are_counted_per_hour(enrolled):
    w = enrolled
    st, pending = w.password()

    # Posts one resend for the pending sign-in and returns (status, body).
    def resend():
        st, out, _ = call(w.base, "/api/auth/resend", method="POST",
                          body={"pending": pending["pending"], "binding": pending["binding"]})
        return st, out

    st, body = resend()
    assert st == 429 and body["reason"] == "cooldown"
    sent = 1
    for _ in range(login.RESENDS_PER_HOUR):
        w.clock.advance(login.RESEND_SECONDS + 1)
        st, body = resend()
        assert st == 200, body
        sent += 1
    w.clock.advance(login.RESEND_SECONDS + 1)
    st, body = resend()
    assert st == 429 and body["reason"] == "send_limit"
    assert len(w.smtp.to(EMAIL)) == sent
    # The latest code still signs in.
    assert w.code(pending, w.smtp.code_for(EMAIL))[0] == 200


# Proves that new sign-ins send at most SENDS_PER_HOUR codes an hour, then get 429
# send_limit.
def test_codes_per_hour_are_limited_across_sign_ins(enrolled):
    w = enrolled
    w.clock.advance(3601)                      # past the enrollment's code
    for _ in range(login.SENDS_PER_HOUR):
        assert w.password()[0] == 200
    st, body = w.password()
    assert st == 429 and body["reason"] == "send_limit"
    assert len(w.smtp.to(EMAIL)) == login.SENDS_PER_HOUR


# Proves that a connect or auth mail failure answers 502 with its kind and no
# binding, sends nothing, and makes no session; a later working sign-in adds one.
def test_failed_delivery_grants_nothing(enrolled):
    w = enrolled
    from harness.access import config

    good = config.load().mail
    config.configure_mail(sender=good.sender, host="127.0.0.1", port=closed_port(),
                          security="none", username=good.username)
    st, body = w.password()
    assert st == 502 and body["kind"] == "connect" and "binding" not in body
    w.smtp.refuse_auth = True
    config.configure_mail(sender=good.sender, host="127.0.0.1", port=w.smtp.port,
                          security="none", username=good.username)
    st, body = w.password()
    assert st == 502 and body["kind"] == "auth"
    assert w.smtp.messages == []
    # No session was made by any of it.
    assert w.access().sessions.devices() == [] or all(
        d["label"] for d in w.access().sessions.devices())
    n = len(w.access().sessions.devices())
    w.smtp.refuse_auth = False
    w.sign_in()
    assert len(w.access().sessions.devices()) == n + 1


# Proves that a server restart ends pending sign-ins (410 "ended") and a new
# sign-in works.
def test_a_restart_ends_pending_sign_ins_without_a_session(enrolled):
    w = enrolled
    st, pending = w.password()
    code = w.smtp.code_for(EMAIL)
    w.restart()
    st, body = w.code(pending, code)
    assert st == 410 and body["reason"] == "ended"
    assert w.sign_in()                       # starting again works


# Proves that signing out makes the session answer 401.
def test_sign_out_ends_the_session(enrolled):
    w = enrolled
    sid = w.sign_in()
    st, out, _ = call(w.base, "/api/access/sign-out", method="POST", body={}, session=sid)
    assert st == 200 and out["signed_out"] is True
    assert w.get("/api/meta", sid)[0] == 401


# Proves that a session unused past the idle time answers 401.
def test_sessions_expire(enrolled):
    w = enrolled
    sid = w.sign_in()
    a = w.access()
    w.clock.advance(a.sessions.idle + 1)
    assert w.get("/api/meta", sid)[0] == 401


# Proves, directly, through the tunnel and through the gateway, that no session
# and a pending binding get 401 and the code makes a working session.
@pytest.mark.parametrize("way", ["direct", "tunnel", "gateway"])
def test_the_same_sign_in_everywhere(enrolled, way):
    w = enrolled
    base = w.tunnel.base if way == "tunnel" else ""
    headers = FWD if way == "gateway" else None
    assert w.get("/api/meta", base=base, headers=headers)[0] == 401
    st, pending = w.password(base=base, headers=headers)
    assert st == 200
    assert w.get("/api/meta", pending["binding"], base=base, headers=headers)[0] == 401
    st, done = w.code(pending, w.smtp.code_for(EMAIL), base=base, headers=headers)
    assert st == 200
    assert w.get("/api/meta", done["session"], base=base, headers=headers)[0] == 200


# Proves that the earlier Google sign-in and setup routes make no session and
# change no owner, and the root page with OAuth-looking parameters is only the
# page.
def test_the_routes_of_earlier_google_sign_in_do_nothing(enrolled):
    w = enrolled
    for path in ("/auth/google/start", "/auth/google/callback?state=x&code=y"):
        st, body = w.get(path)
        assert st in (401, 404) and "session" not in body
    for path in ("/api/auth/finish", "/api/auth/device", "/api/auth/code",
                 "/api/setup/google", "/api/setup/email", "/api/setup/email/test",
                 "/api/setup/enroll"):
        st, body, _ = call(w.base, path, method="POST", body={"pending": "x", "code": "1"})
        assert st in (401, 403, 404) and "session" not in body
    # The page's root with OAuth-looking parameters is just the page.
    st, body, _ = call(w.base, "/?state=a&code=b")
    assert st == 200 and "_text" in body
    assert owner.load().email == EMAIL


# Sends a sign-in POST with a raw body and headers, so a malformed request can be made.
# Returns: the status, or None when the server closed the connection without answering.
def _raw_post(w, body: bytes, headers: dict) -> int | None:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=30)
    try:
        conn.putrequest("POST", "/api/auth/sign-in")
        for k, v in {"Content-Type": "application/json", **headers}.items():
            conn.putheader(k, v)
        conn.endheaders(body)
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


# Proves the failure count is taken before the password is hashed: a burst of wrong
# passwords sent together gets no more tries than the limit, and no more than two
# hashes run at once.
def test_a_burst_of_wrong_passwords_cannot_outrun_the_failure_limit(enrolled, monkeypatch):
    import threading
    import time

    w = enrolled
    running, peak, lock = 0, 0, threading.Lock()

    def slow_verify(password, stored):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
        time.sleep(0.2)
        with lock:
            running -= 1
        return False

    monkeypatch.setattr(login.passwords, "verify", slow_verify)
    results = []
    threads = [threading.Thread(target=lambda: results.append(w.password(password="wrong")[0]))
               for _ in range(login.FAILS_PER_ACCOUNT + 8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(401) == login.FAILS_PER_ACCOUNT
    assert results.count(429) == 8
    assert peak <= 2


# Proves a right password gives its reserved failure back: nothing stays counted.
def test_a_right_password_leaves_no_failure_counted(enrolled):
    assert enrolled.password()[0] == 200
    events = enrolled.access().logins._fails._events
    assert not any(events.values())


# Proves a lone surrogate in a JSON string is a 400, and verify() says False.
def test_a_lone_surrogate_in_a_password_is_a_400(enrolled):
    from harness.access import passwords

    st, _ = enrolled.password(password="x\ud800")
    assert st == 400
    assert passwords.verify("x\ud800", passwords.hash_password("right one")) is False


# Proves deeply nested JSON and a non-numeric Content-Length are answered, not dropped.
def test_malformed_bodies_get_an_answer(enrolled):
    nested = b"[" * 200_000
    assert _raw_post(enrolled, nested, {"Content-Length": str(len(nested))}) is not None
    assert _raw_post(enrolled, b"{}", {"Content-Length": "abc"}) is not None


# Proves a client that stalls is dropped after the handler's timeout rather than held.
def test_a_stalled_connection_is_dropped(enrolled, monkeypatch):
    import socket

    from harness.ui import server

    assert server.Handler.timeout == 60
    monkeypatch.setattr(server.Handler, "timeout", 0.5)
    s = socket.create_connection(("127.0.0.1", enrolled.port), timeout=10)
    try:
        s.sendall(b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n")    # the headers never end
        assert s.recv(1024)[:12] in (b"", b"HTTP/1.0 408")   # not this test's own timeout
    finally:
        s.close()


# A browser that was signed in before is not kept out by what others guess from the same address: its own wrong passwords
# count against it alone, as many as anyone's. One whose session was revoked, or that only says it was here, waits as
# everyone else does; and being known opens nothing.
def test_others_who_guess_do_not_keep_out_a_browser_that_was_signed_in_before(enrolled):
    w = enrolled

    # Returns: The status of a sign-in with ``password`` by the browser whose last session was ``known``.
    def sign_in(known="", password=PASSWORD) -> int:
        return call(w.base, "/api/auth/sign-in", method="POST", body={"email": EMAIL, "password": password, "known": known})[0]

    mine, lost = w.sign_in(), w.sign_in()
    assert call(w.base, "/api/access/sign-out", method="POST", body={}, session=mine)[0] == 200
    store = w.access().sessions
    assert store.revoke(next(d["device"] for d in store.devices(lost) if d["current"]))
    w.smtp.messages.clear()
    for _ in range(login.FAILS_PER_ACCOUNT):
        assert sign_in(password="not the password at all") == 401
    assert [sign_in(k) for k in ("", "x" * 43, lost, "y" * 5000)] == [429] * 4
    assert sign_in(mine) == 200 and w.get("/api/meta", mine)[0] == 401
    for _ in range(login.FAILS_PER_ACCOUNT):
        assert sign_in(mine, "not the password at all") == 401
    assert sign_in(mine) == 429
    # It is known after a restart too, and not once every session was ended.
    w.restart()
    assert [sign_in(password="not the password at all") for _ in range(login.FAILS_PER_ACCOUNT)] == [401] * login.FAILS_PER_ACCOUNT
    assert (sign_in(), sign_in(mine)) == (429, 200)
    w.access().sessions.revoke_all()
    assert w.access().sessions.known(mine, owner.subject(owner.load())) == ""
