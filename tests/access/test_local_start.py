# tests/access/test_local_start.py
# Purpose: Checks Haskap without sign-in (harness.access.owner, local) on the real UI server: the setup
#   link alone starts it, once; its session works on this computer and never through the gateway;
#   a new link made in the terminal opens another browser, and a browser already in keeps its
#   session; it is refused while other devices can reach Haskap, which cannot be turned on before
#   sign-in is added; adding it takes a Gmail address, a password, an app password and the emailed
#   code, ends the other sessions, and from then on only the password and a code sign in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness import install
from harness.access import files, owner, setup
from harness.runtime import remote_access
from tests.support import owner_auth_world
from tests.support.owner_auth_world import (
    APP_PASSWORD,
    FWD,
    GMAIL,
    PASSWORD,
    REMOTE,
    call,
)

gmail = owner_auth_world.gmail
START = "/api/setup/start"


# The Gmail stand-in's world with remote access off, as a new installation is.
@pytest.fixture
def world(gmail):
    remote_access.disable()
    return gmail


# Starts Haskap without sign-in. Returns: the session.
def _start(w) -> str:
    st, got = w.setup(w.grant(), START, {})
    assert st == 200 and got["enrolled"] and got["local"], got
    return got["session"]


# POSTs body to path in session. Returns: (status, body).
def _post(w, session: str, path: str, body: dict, headers=None):
    st, out, _ = call(w.base, path, method="POST", body=body, session=session, headers=headers)
    return st, out


def test_the_setup_link_alone_starts_it_once(world):
    w = world
    grant = w.grant()
    assert w.setup(grant, "/api/setup/status")[1]["start"] is True
    st, got = w.setup(grant, START, {})
    assert st == 200, got
    assert owner.load().local and owner.load().public()["email"] == ""
    assert w.get("/api/meta", got["session"])[0] == 200
    assert w.get("/api/auth/status")[1] == {"owner": True, "ready": False, "password_set": False,
                                            "local": True, "signed_in": False}
    assert w.get("/api/access", got["session"])[1]["owner"]["local"] is True
    # The link is spent, no password opens it, and nothing is left to set up.
    assert w.setup(grant, START, {})[0] == 403
    assert w.password(email="", password="")[0] == 401
    assert {s["state"] for s in install.config_steps()} == {"done"}
    assert w.smtp.messages == []


def test_nothing_but_a_link_from_this_computer_starts_it(world):
    w = world
    for headers in ({}, FWD):
        st, _out, _ = call(w.base, START, method="POST", body={}, headers=headers)
        assert st == 403
    st, _out = w.setup(w.grant(), START, {}, headers=FWD)
    assert st == 403 and owner.load() is None


def test_a_new_link_opens_another_browser_and_keeps_one_already_in(world):
    w = world
    first = _start(w)
    assert setup.needed() == setup.OPEN
    # Recovery has nothing to recover here: it is the same link. It sets nobody up.
    grant = w.grant(recover=True)
    assert w.setup(grant, "/api/setup/status")[1]["mode"] == "open"
    assert w.submit_gmail(grant)[0] == 404
    st, second = w.setup(grant, START, {})
    assert st == 200 and second["session"] != first and not second["enrolled"]
    assert w.setup(grant, START, {})[0] == 403
    st, again = w.setup(w.grant(), START, {}, headers={"X-Haskap-Session": first})
    assert st == 200 and again["session"] == first
    assert len(w.access().owner_devices(first)) == 2


def test_its_session_is_this_computers_alone(world):
    w = world
    session = _start(w)
    assert w.get("/api/meta", session, base=w.tunnel.base)[0] == 200
    # Remote access cannot be turned on; even with it on by hand, the gateway lets no session in.
    for action in ("enable", "start"):
        st, out = _post(w, session, f"/api/access/{action}", {"origin": REMOTE})
        assert st == 200 and out["ok"] is False, out
    with pytest.raises(ValueError, match="Add sign-in first"):
        remote_access.enable(REMOTE)
    record = files.read_json(owner.owner_path())
    owner.owner_path().unlink()
    remote_access.enable(REMOTE)
    files.write_json(owner.owner_path(), record)
    assert w.get("/api/meta", session, headers=FWD)[0] == 401
    assert w.get("/api/auth/status", session, headers=FWD)[1]["signed_in"] is False
    assert w.get("/api/meta", session)[0] == 200
    # And it is not started without sign-in while other devices can reach it.
    st, out = w.setup(w.grant(), START, {})
    assert st == 409 and out["reason"] == "remote_on"


def test_sign_in_is_added_with_an_emailed_code(world):
    w = world
    session, other = _start(w), w.setup(w.grant(), START, {})[1]["session"]
    ask = {"what": "account", "email": GMAIL, "password": PASSWORD, "app_password": APP_PASSWORD}
    for change, field in (({"email": "x"}, "email"), ({"email": "a@outlook.com"}, "email"),
                          ({"password": "short"}, "password"), ({"app_password": ""}, "app_password"),
                          ({"app_password": "aaaa bbbb cccc dddd"}, "app_password")):
        st, out = _post(w, session, "/api/access/account", {**ask, **change})
        assert st == 400 or out["reason"] == "mail", out
        assert out["field"] == field and not out["ok"], out
    for what in ("password", "email"):
        st, out = _post(w, session, "/api/access/account", {"what": what, "current_password": ""})
        assert st == 409 and out["reason"] == "no_sign_in"
    assert owner.load().local
    st, sent = _post(w, session, "/api/access/account", ask)
    assert st == 200, sent
    assert owner.load().local, "not before the code"
    st, out = _post(w, session, "/api/access/account/verify",
                    {"pending": sent["pending"], "code": w.smtp.code_for(GMAIL)})
    assert st == 200 and out["changed"] == "account" and out["other_sessions_ended"] == 1, out
    current = owner.load()
    assert current.email == GMAIL and current.has_password and not current.local
    assert w.get("/api/meta", session)[0] == 200 and w.get("/api/meta", other)[0] == 401
    # Now it signs in as any other does, no link opens it, and remote access can be turned on.
    assert w.get("/api/meta", w.sign_in(email=GMAIL))[0] == 200
    assert setup.needed() == ""
    with pytest.raises(setup.SetupError):
        setup.begin()
    st, out = _post(w, session, "/api/access/account", ask)
    assert st == 409
    assert remote_access.enable(REMOTE).enabled


# A record that lost its address and password is an owner who cannot sign in, not one without
# sign-in: no link opens it.
def test_a_damaged_record_is_not_one_without_sign_in(world):
    files.write_json(owner.owner_path(), {"id": "x" * 24, "version": 2})
    assert not owner.load().local and setup.needed() == ""
    files.write_json(owner.owner_path(), {"id": "x" * 24, "local": True, "email": GMAIL})
    assert not owner.load().local
