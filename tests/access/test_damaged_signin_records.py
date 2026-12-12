# tests/access/test_damaged_signin_records.py
# Purpose: Checks that a sign-in session or setup grant whose stored times are damaged is
#   refused like an expired one, never raises and never grants access.
# Used by: pytest (scripts/run_tests.py collects it).
# The sessions file and the setup grant and draft are edited by hand in the test's own
# settings folder: a created, last_seen or expires_at time that is a string, null, a bool,
# NaN, an infinity, a huge (far future) value, negative or missing. Such a record reads as
# ended: the request is answered "not signed in" (or the setup link as expired), a valid
# session beside it keeps working, and reading writes nothing.

from __future__ import annotations

import json
import time

import pytest

from harness.access import config, files, sessions, web
from harness.access import setup as access_setup
from tests.access.test_access_sessions import Clock, _store, enroll_owner
from tests.support import signin

# Stored times that are not a sound time: wrong type, NaN, infinities, far future, negative.
BAD = ["1700000000", "", None, True, [1], {"t": 1}, float("nan"), float("inf"),
       float("-inf"), 1e300, 10 ** 30, -5.0, 0]


# Returns the sessions file as JSON.
def _sessions() -> dict:
    return json.loads(config.sessions_path().read_text(encoding="utf-8"))


# Rewrites one stored field of every session but keep (a record key) to value; value ...
#   removes the field.
def _damage(field: str, value, keep: str = "") -> None:
    doc = _sessions()
    for k, rec in doc["sessions"].items():
        if k != keep:
            if value is ...:
                rec.pop(field, None)
            else:
                rec[field] = value
    config.sessions_path().write_text(json.dumps(doc), encoding="utf-8")


# A session whose created or last_seen time is damaged (or missing) is refused by the store
# and by the server's access check, with no error; a valid session beside it still works; the
# damaged record is not rewritten on read; the owner's device list leaves it out.
@pytest.mark.parametrize("field", ["created", "last_seen"])
@pytest.mark.parametrize("bad", [*BAD, ...])
def test_a_damaged_session_time_is_refused_like_an_expired_one(field, bad):
    clock = Clock()
    sent: list[str] = []
    a = web.Access(clock=clock, send=lambda to, code, origin="", **k: sent.append(code) or "t")
    signin.enroll()
    good, bad_sid = _sign_in(a, sent), _sign_in(a, sent)
    assert a.authorize(good) and a.authorize(bad_sid)
    _damage(field, bad, keep=sessions._key(good))
    before = config.sessions_path().read_bytes()
    clock.advance(1)
    assert a.authorize(bad_sid) is None
    assert _store(clock).check(bad_sid) is None
    assert config.sessions_path().read_bytes() == before, "a refused damaged record is not rewritten"
    # The valid session beside it keeps working, and only it is listed.
    assert a.authorize(good) is not None
    assert len(a.owner_devices(good)) == 1
    # The page's own request: "not signed in", not an error.
    r = a.devices(bad_sid)
    assert r.status == 401


# Signs the owner in once through a and returns the new session id.
def _sign_in(a, sent: list[str]) -> str:
    started = a.sign_in({"email": signin.OWNER_EMAIL, "password": signin.OWNER_PASSWORD},
                        client="127.0.0.1", origin="http://127.0.0.1:8765")
    assert started.status == 200, started.body
    done = a.verify({"pending": started.body["pending"], "binding": started.body["binding"],
                     "code": sent[-1]}, client="127.0.0.1")
    assert done.status == 200, done.body
    return done.body["session"]


# A sessions file whose "sessions" value has the wrong type reads as no session (no error),
#   and a new session can still be issued over it.
@pytest.mark.parametrize("raw", [[], "x", 3, None])
def test_a_sessions_file_of_the_wrong_shape_reads_as_signed_out(raw):
    clock = Clock()
    store = _store(clock)
    sid, _ = store.issue(label="L")
    config.sessions_path().write_text(json.dumps({"version": 1, "sessions": raw}), encoding="utf-8")
    assert _store(clock).check(sid) is None and _store(clock).devices() == []
    sid2, _ = _store(clock).issue(label="L2")
    assert _store(clock).check(sid2) is not None


# A setup grant whose expiry is damaged, or further ahead than a grant lasts, reads as expired:
# check() grants no mode, status() says closed; a draft with a damaged created time is not
# carried over. A sound grant made just before still works.
@pytest.mark.parametrize("bad", [*BAD, "far-ahead"])
def test_a_damaged_setup_grant_or_draft_reads_as_expired(bad):
    now = time.time()
    if bad == "far-ahead":
        bad = now + access_setup.GRANT_SECONDS * 50
    g = access_setup.begin(now=now)
    assert access_setup.check(g.token, now=now) == access_setup.FIRST_RUN
    rec = json.loads(access_setup.grant_path().read_text(encoding="utf-8"))
    rec["expires_at"] = bad
    access_setup.grant_path().write_text(json.dumps(rec), encoding="utf-8")
    before = access_setup.grant_path().read_bytes()
    assert access_setup.check(g.token, now=now) == ""
    st = access_setup.status(now=now)
    assert st["open"] is False and st["expires_at"] is None
    assert access_setup.expires_at() == 0.0
    assert access_setup.grant_path().read_bytes() == before
    # A draft: a damaged created time is never "young".
    g2 = access_setup.begin(now=now)
    access_setup.save_draft(g2.token, email="owner@example.com")
    d = json.loads(access_setup.draft_path().read_text(encoding="utf-8"))
    d["created"] = bad
    access_setup.draft_path().write_text(json.dumps(d), encoding="utf-8")
    assert access_setup.resumable(now=now) is False
    access_setup.begin(now=now)
    assert not access_setup.draft_path().exists(), "a damaged draft is not carried to a new link"


# files.stamp accepts only a finite positive number not far ahead of now.
def test_stamp_accepts_only_sound_times():
    now = 1_800_000_000.0
    assert files.stamp(now - 10, now) == now - 10 and files.stamp(int(now), now) == now
    assert files.stamp(now + files.CLOCK_SLACK, now) == now + files.CLOCK_SLACK
    assert files.stamp(now + files.CLOCK_SLACK + 1, now) is None
    assert files.stamp(now + 3600, now, 3600) == now + 3600
    for v in BAD:
        assert files.stamp(v, now) is None, v


# The enrolled owner's own sessions keep working (the helper used elsewhere still signs in).
def test_valid_sessions_are_unchanged():
    clock = Clock()
    a = web.Access(clock=clock, send=lambda to, code, origin="", **k: a.sent.append((to, code))
                   or "t")
    a.sent = []
    sid = enroll_owner(a)
    clock.advance(3600)
    assert a.authorize(sid) is not None
    assert a.authorize(sid) is not None
