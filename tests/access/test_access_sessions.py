# tests/access/test_access_sessions.py
# Purpose: Checks remembered, revocable browser sessions.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/access/test_damaged_signin_records.py imports Clock, _store and enroll_owner.
#
# Boundaries checked: a session is refused once revoked (from the page or from the
# terminal, which is another process), once unused for the idle timeout, and once
# older than the maximum age, all checked on each request while the server runs.
# Only SHA-256 hashes of session ids are stored, in an owner-only file. Each write
# of the sessions file leaves a line in a bounded, owner-only writers log.

from __future__ import annotations

import os
import stat
import time

import pytest

from harness.access import config, sessions, web
from tests.support import signin

DAY = 86400


# Settable clock for the session store and access module; advance() moves it.
class Clock:
    # Starts at the current wall-clock time.
    def __init__(self) -> None:
        self.now = time.time()

    # Returns the clock's current time in seconds.
    def __call__(self) -> float:
        return self.now

    # Moves the clock forward by `seconds`.
    def advance(self, seconds: float) -> None:
        self.now += seconds


# Provides a fresh Clock per test.
@pytest.fixture
def clock():
    return Clock()


# Provides the access module as the server uses it, on `clock`, per test; codes
# are collected in `access.sent` instead of emailed.
@pytest.fixture
def access(clock):
    sent: list[tuple[str, str]] = []
    a = web.Access(clock=clock, send=lambda to, code, origin="", **k: sent.append((to, code))
                   or "test")
    a.sent = sent
    return a


# Signs the owner in through the access module: the password, then the code it
# sent.
# Returns: the verify Result (its body holds the session).
# Errors: AssertionError when the password step does not answer 200.
def sign_in(access) -> web.Result:
    started = access.sign_in({"email": signin.OWNER_EMAIL, "password": signin.OWNER_PASSWORD},
                             client="127.0.0.1", origin="http://127.0.0.1:8765")
    assert started.status == 200, started.body
    return access.verify({"pending": started.body["pending"],
                          "binding": started.body["binding"], "code": access.sent[-1][1]},
                         client="127.0.0.1")


# Enrolls the test owner and signs in once.
# Returns: the new session id.
def enroll_owner(access) -> str:
    signin.enroll()
    return sign_in(access).body["session"]



# Opens a SessionStore on the configured sessions file with `clock` and the given
# idle and maximum lifetimes (14 and 90 days by default).
def _store(clock, **kw):
    return sessions.SessionStore(config.sessions_path(), idle_seconds=kw.get("idle", 14 * DAY),
                                 max_age_seconds=kw.get("max_age", 90 * DAY), clock=clock)


# Checks the default lifetimes: 14 days idle and 90 days in all.
def test_lifetimes_default_to_fourteen_days_idle_and_ninety_days_in_all():
    cfg = config.load()
    assert (cfg.idle_days, cfg.max_age_days) == (14, 90)


# Proves the storage boundary: the sessions file holds the id's hash, never the id,
# and is mode 0600.
def test_only_hashes_are_stored_owner_only(clock):
    store = _store(clock)
    sid, _ = store.issue(label="Firefox on macOS", client="198.51.100.4")
    text = config.sessions_path().read_text(encoding="utf-8")
    assert sid not in text and sessions._key(sid) in text
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(config.sessions_path().stat().st_mode) == 0o600
    assert store.check(sid).label == "Firefox on macOS"


# Proves that a session used every 13 days stays valid and one then unused for 14
# days is refused and no longer listed.
def test_idle_expiry_is_enforced_while_the_server_runs(clock):
    store = _store(clock)
    sid, _ = store.issue()
    for _ in range(4):                         # used every 13 days: stays signed in
        clock.advance(13 * DAY)
        assert store.check(sid) is not None
    clock.advance(14 * DAY)                    # then unused for 14 days
    assert store.check(sid) is None
    assert store.devices() == []


# Proves that a session used daily is refused once it reaches 90 days.
def test_the_maximum_age_ends_a_session_however_often_it_is_used(clock):
    store = _store(clock)
    sid, _ = store.issue()
    for _ in range(89):
        clock.advance(DAY)
        assert store.check(sid) is not None
    clock.advance(DAY)
    assert store.check(sid) is None


# Proves idle expiry through web.Access: authorize keeps a session used within
# the idle time, then refuses it, and its device list answers 401.
def test_idle_expiry_is_enforced_through_the_web_surface(access, clock):
    sid = enroll_owner(access)
    clock.advance(14 * DAY - 1)
    assert access.authorize(sid) is not None
    clock.advance(14 * DAY - 1)
    assert access.authorize(sid) is not None
    clock.advance(14 * DAY)
    assert access.authorize(sid) is None
    assert access.devices(sid).status == 401


# Proves that revoking another device from the page refuses that session at once,
# keeps the current one, and a second revoke answers 404.
def test_a_revoked_session_is_refused(access, clock):
    local = enroll_owner(access)
    clock.advance(60)
    remote = sign_in(access).body["session"]
    listed = access.devices(local).body["devices"]
    assert [d["current"] for d in listed] == [False, True]      # newest first
    other = next(d["device"] for d in listed if not d["current"])
    done = access.revoke(local, other)
    assert done.status == 200 and done.body["signed_out"] is False
    assert access.authorize(remote) is None
    assert access.authorize(local) is not None
    assert access.revoke(local, other).status == 404


# Proves that a revoke made through a separate store (as `harness access sessions
# revoke` does from another process) is refused by the running access module.
def test_a_session_revoked_from_the_terminal_is_refused_by_the_running_server(
        access, clock):
    sid = enroll_owner(access)
    assert access.authorize(sid) is not None
    terminal = _store(clock)                   # `harness access sessions revoke`, elsewhere
    device = terminal.devices()[0]["device"]
    assert terminal.revoke(device)
    assert access.authorize(sid) is None


# Proves that the server's last-use write after another store revoked everything
# does not restore the revoked session.
def test_the_servers_last_use_write_does_not_bring_back_a_revoked_session(clock):
    server = _store(clock)
    sid, _ = server.issue()
    assert server.check(sid) is not None
    terminal = _store(clock)
    terminal.revoke_all()
    clock.advance(sessions.TOUCH_SECONDS + 1)
    assert server.check(sid) is None
    assert _store(clock).devices() == []


# Checks that signing out ends only that session, and revoking "all" ends every
# session including the caller's.
def test_signing_out_and_revoking_everything(access):
    a = enroll_owner(access)
    b = sign_in(access).body["session"]
    assert access.sign_out(b).body == {"signed_out": True}
    assert access.authorize(b) is None and access.authorize(a) is not None
    c = sign_in(access).body["session"]
    everything = access.revoke(c, "all")
    assert everything.body["revoked"] == 2 and everything.body["signed_out"] is True
    assert access.authorize(a) is None and access.authorize(c) is None


# Proves that None, empty, oversized and unknown ids are refused.
def test_sessions_are_refused_for_ids_that_are_not_ones(clock):
    store = _store(clock)
    store.issue()
    for sid in (None, "", "x" * 500, "not-a-session"):
        assert store.check(sid) is None


# Returns the decoded lines of the writers log beside the sessions file at `path`.
def _writers(path) -> list[dict]:
    import json

    return [json.loads(line) for line in sessions.writers_path(path).read_text(encoding="utf-8").splitlines()]


# Checks that each sessions file write (create, touch, revoke-all from another
# process, expiry) leaves a line naming when, which process and why, that requests
# within the touch interval write nothing, and that the 0600 log holds no session
# id, key or handle.
def test_each_write_of_the_sessions_file_says_when_which_process_and_why(clock, tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    path = tmp_path / "config" / "access-sessions.json"
    store = sessions.SessionStore(path, idle_seconds=14 * DAY, max_age_seconds=90 * DAY, clock=clock)
    sid, _ = store.issue(label="Firefox on macOS", client="198.51.100.4")
    written = (path.stat().st_ino, path.stat().st_mtime_ns)
    # Polling: used, not written.
    for _ in range(5):
        clock.advance(60)
        assert store.check(sid) is not None
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == written
    assert [w["reason"] for w in _writers(path)] == ["created"]
    clock.advance(sessions.TOUCH_SECONDS)
    assert store.check(sid) is not None
    # Another process (`harness access sessions revoke --all`) ends them all.
    root = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, "-c",
                    ("import sys; from harness.access import sessions;"
                     " sessions.SessionStore(__import__('pathlib').Path(sys.argv[1]), idle_seconds=9e9,"
                     " max_age_seconds=9e9).revoke_all()"), str(path)],
                   cwd=root, env={**os.environ, "PYTHONPATH": str(root)}, check=True, timeout=120)
    # And a session left unused past the idle limit is removed when presented.
    old, _ = store.issue()
    clock.advance(15 * DAY)
    assert store.check(old) is None
    lines = _writers(path)
    assert [w["reason"] for w in lines] == ["created", "touch", "revoke-all", "created", "expired"], lines
    assert [w["sessions"] for w in lines] == [1, 1, 0, 1, 0], lines
    me = [w for w in lines if w["reason"] != "revoke-all"]
    assert {w["pid"] for w in me} == {os.getpid()}, lines
    other = lines[2]
    assert other["pid"] != os.getpid() and other["argv"][:2] == ["-c", str(path)], other
    # When: real UTC times, after the process started.
    for w in lines:
        assert w["at"].endswith("Z") and w["process_started"] and w["process_started"] <= w["at"], w
    # Nothing a browser or an attacker could use; owner-only.
    log = sessions.writers_path(path)
    text = log.read_text(encoding="utf-8")
    assert sid not in text and sessions._key(sid) not in text
    assert sessions.handle(sessions._key(sid)) not in text
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert log.name == "access-sessions.writers.log" and stat.S_IMODE(log.stat().st_mode) == 0o600


# Checks that the writers log stays within WRITERS_MAX bytes, keeps whole lines and
# keeps the newest line.
def test_the_writers_log_keeps_its_newest_lines_within_its_bound(clock, tmp_path, monkeypatch):
    monkeypatch.setattr(sessions, "WRITERS_MAX", 2000)
    monkeypatch.setattr("sys.argv", ["harness", "ui", "--port", "8766"])    # lines of ~170 bytes
    path = tmp_path / "access-sessions.json"
    store = sessions.SessionStore(path, idle_seconds=14 * DAY, max_age_seconds=90 * DAY, clock=clock)
    sid, _ = store.issue()
    for _ in range(60):
        clock.advance(sessions.TOUCH_SECONDS)
        store.check(sid)
    store.revoke_all()
    log = sessions.writers_path(path)
    assert log.stat().st_size <= 2000
    lines = _writers(path)                      # whole lines only
    assert 3 <= len(lines) < 61 and lines[-1]["reason"] == "revoke-all", lines


# A browser whose session ended stays known: of more than are kept, those that ended last, however often the file is read and
# written in between, and each for a year.
def test_the_browsers_that_signed_out_last_stay_known_for_a_year(clock):
    store = _store(clock)
    gone = []
    for _ in range(sessions.ENDED_MAX + 30):
        gone.append(store.issue(subject="me")[0])
        clock.advance(1)
        assert store.revoke_sid(gone[-1])
        store = _store(clock)
    assert [bool(store.known(sid, "me")) for sid in gone] == [False] * 30 + [True] * sessions.ENDED_MAX
    assert not store.known(gone[-1], "another owner")
    clock.advance(sessions.ENDED_SECONDS - 2)
    assert store.known(gone[-1], "me") and not store.known(gone[-5], "me")
    clock.advance(5)
    assert not store.known(gone[-1], "me")
    store.issue(subject="me")
    assert '"ended": {}' in store.path.read_text(encoding="utf-8")
