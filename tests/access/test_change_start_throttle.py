# tests/access/test_change_start_throttle.py
# Purpose: The current-password check of an account change is limited like a sign-in.
from __future__ import annotations

from harness.access import login
from tests.access.test_access_sessions import access, clock, enroll_owner  # noqa: F401
from tests.support import signin


def _try(access, sid, password, client="127.0.0.1"):  # noqa: F811
    return access.change_start(
        sid, {"what": "password", "current_password": password, "new_password": "x",
              "confirm_password": "x"}, client=client, origin="http://127.0.0.1")


def test_wrong_current_passwords_are_refused_then_throttled(access):  # noqa: F811
    sid = enroll_owner(access)
    statuses = [_try(access, sid, f"guess-{i}").status for i in range(login.FAILS_PER_ACCOUNT + 3)]
    assert statuses[:login.FAILS_PER_ACCOUNT] == [401] * login.FAILS_PER_ACCOUNT
    assert set(statuses[login.FAILS_PER_ACCOUNT:]) == {429}


def test_throttled_even_for_the_right_password_until_the_window_passes(access, clock):  # noqa: F811
    sid = enroll_owner(access)
    for i in range(login.FAILS_PER_ACCOUNT):
        _try(access, sid, f"guess-{i}")
    assert _try(access, sid, signin.OWNER_PASSWORD).status == 429
    clock.now += login.FAIL_WINDOW + 1
    # Right password, weak new one: it got past the password check.
    assert _try(access, sid, signin.OWNER_PASSWORD).status == 400


def test_a_right_password_does_not_use_up_the_allowance(access):  # noqa: F811
    sid = enroll_owner(access)
    for _ in range(login.FAILS_PER_ACCOUNT * 2):
        assert _try(access, sid, signin.OWNER_PASSWORD).status == 400
