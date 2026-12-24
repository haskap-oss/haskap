# tests/access/test_owner_auth_enrollment.py
# Purpose: Checks the first owner's enrollment on the real UI server.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Uses an SMTP stand-in as the mail service (tests/support/owner_auth_world.py).
# Boundaries checked: enrollment needs the setup grant ./setup.sh makes in the
# terminal, used from this computer (directly or through an SSH tunnel, never
# through the HTTPS gateway); the owner's address, a password and working mail
# settings; and the code emailed to that address. Without the grant no setup
# route answers; a failed delivery says what to fix, keeps what was entered (the
# password only as a hash) and grants nothing; once enrolled, every setup route
# closes and nobody else can enroll.

from __future__ import annotations

import json
import os
import stat
import time

from harness.access import config, owner, passwords
from harness.access import setup as access_setup
from tests.support import owner_auth_world, signin
from tests.support.owner_auth_world import EMAIL, FWD, PASSWORD, call
from tests.support.smtp_standin import closed_port

SETUP_ROUTES = ("/api/setup/status", "/api/setup/owner", "/api/setup/resend",
                "/api/setup/verify")

auth = owner_auth_world.auth


# Calls every setup route with `grant` (a placeholder body for the POST routes).
# Returns: the (status, body) of each call, in SETUP_ROUTES order.
def _setup_calls(w, grant, *, base="", headers=None):
    out = []
    for path in SETUP_ROUTES:
        body = None if path.endswith("status") else {"email": "x@example.org", "code": "000000"}
        out.append(w.setup(grant, path, body, base=base, headers=headers))
    return out


# Proves the whole first-run path: the grant opens the setup page, the code
# request grants nothing, the code enrolls the owner (hashed password in a 0600
# file) with a working session, and the grant and draft are then gone.
def test_fresh_enrollment_with_the_terminal_grant(auth):
    w = auth
    st, status = w.get("/api/auth/status")
    assert st == 200 and status == {"owner": False, "ready": False, "password_set": False,
                                    "local": False, "signed_in": False}
    grant = w.grant()
    st, page = w.setup(grant, "/api/setup/status")
    assert st == 200 and page["mode"] == "first_run" and page["mail"]["ready"] is False
    assert {p["id"] for p in page["mail"]["presets"]} >= {"gmail", "microsoft365", "other"}
    st, sent = w.submit_setup(grant)
    assert st == 200, sent
    assert sent["sent_to"] == [{"role": "new", "address": "o***r@example.org"}]
    # Nothing is granted by the code request: no owner, no session.
    assert owner.load() is None
    assert w.get("/api/meta")[0] == 401
    # The code went through the SMTP stand-in, logged in with the saved credential.
    assert w.smtp.logins == [w.smtp.username] and w.smtp.to(EMAIL)
    st, done = w.setup(grant, "/api/setup/verify",
                       {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and done["enrolled"] is True
    me = owner.load()
    assert me.email == EMAIL and me.has_password and me.email_verified_at > 0
    assert passwords.verify(PASSWORD, me.password_hash)
    assert PASSWORD not in owner.owner_path().read_text(encoding="utf-8")
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(owner.owner_path().stat().st_mode) == 0o600
    assert w.get("/api/meta", done["session"])[0] == 200
    # The grant is spent and the setup page's progress is gone.
    assert access_setup.check(grant) == "" and not access_setup.draft_path().exists()
    assert config.mail_ready() and config.load().mail.host == "127.0.0.1"


# Proves that without a grant, or with a made-up one, every setup route answers
# 403 and nothing is configured or sent.
def test_without_a_grant_no_setup_route_answers_and_nothing_is_configured(auth):
    w = auth
    for st, body in _setup_calls(w, ""):
        assert st == 403 and body["reason"] == "no_link"
    for st, body in _setup_calls(w, "not-a-grant-token-at-all"):
        assert st == 403
    assert owner.load() is None and not config.config_path().exists()
    assert w.smtp.messages == []


# Proves that an expired grant and a grant replaced by a newer one are refused.
def test_an_expired_or_replaced_grant_is_refused(auth):
    w = auth
    old = access_setup.begin(now=time.time() - access_setup.GRANT_SECONDS - 5).token
    for st, _body in _setup_calls(w, old):
        assert st == 403
    first = w.grant()
    second = w.grant()
    assert w.setup(first, "/api/setup/status")[0] == 403
    assert w.setup(second, "/api/setup/status")[0] == 200


# Proves that a used grant and its code do nothing more and cannot enroll another
# address.
def test_a_grant_is_single_use(auth):
    w = auth
    grant = w.grant()
    st, sent = w.submit_setup(grant)
    code = w.smtp.code_for(EMAIL)
    assert w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": code})[0] == 200
    # Spent: the same grant (and its code) do nothing more.
    st, _ = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": code})
    assert st == 403
    st, _body = w.submit_setup(grant, email="intruder@example.net")
    assert st == 403 and owner.load().email == EMAIL


# Proves that setup routes refuse gateway requests ("remote") and that enrollment
# works through the SSH tunnel.
def test_setup_works_through_a_tunnel_but_never_through_the_gateway(auth):
    w = auth
    grant = w.grant()
    for st, body in _setup_calls(w, grant, headers=FWD):
        assert st == 403 and body["reason"] == "remote"
    st, sent = w.submit_setup(grant, base=w.tunnel.base)
    assert st == 200, sent
    st, done = w.setup(grant, "/api/setup/verify",
                       {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)},
                       base=w.tunnel.base)
    assert st == 200 and done["session"]


# Proves that after enrollment no first-run grant can be made, planted first-run
# and earlier "repair" grant files open nothing, a stranger's sign-in sends
# nothing, and the retired enrollment route makes no session.
def test_setup_closes_after_enrollment_and_nobody_else_can_register(auth):
    w = auth
    session = w.enroll()
    # A new first-run grant cannot be made at all once an owner exists.
    try:
        access_setup.begin()
        raise AssertionError("a first-run grant was made with an owner")
    except access_setup.SetupError:
        pass
    # A grant file planted as first_run (an earlier one, say) opens nothing.
    planted = "planted-first-run-token"
    from harness.access import files

    files.write_json(access_setup.grant_path(), {
        "version": 2, "token_sha256": access_setup.grant_hash(planted), "mode": "first_run",
        "created": time.time(), "expires_at": time.time() + 3600})
    for st, _ in _setup_calls(w, planted):
        assert st == 403
    # An earlier version's "repair" grant opens nothing either.
    files.write_json(access_setup.grant_path(), {
        "version": 1, "token_sha256": access_setup.grant_hash(planted), "mode": "repair",
        "created": time.time(), "expires_at": time.time() + 3600})
    for st, _ in _setup_calls(w, planted):
        assert st == 403
    # Someone else signing in with their own address and a password gets nothing,
    # and no code is sent to them.
    before = len(w.smtp.messages)
    st, body = w.password(email="stranger@example.net", password="their own long password")
    assert st == 401 and body["reason"] == "wrong" and len(w.smtp.messages) == before
    # The retired enrollment route does nothing.
    st, body, _ = call(w.base, "/api/setup/enroll", method="POST", body={},
                       headers={signin.SETUP_HEADER: planted})
    assert st in (403, 404) and "session" not in body
    assert owner.load().email == EMAIL and w.get("/api/meta", session)[0] == 200


# Checks that a weak password, a bad address and missing mail settings are refused
# with the field named, and nothing is sent or enrolled.
def test_weak_passwords_and_bad_addresses_are_refused(auth):
    w = auth
    grant = w.grant()
    st, body = w.submit_setup(grant, password="short")
    assert st == 400 and body["field"] == "password"
    st, body = w.submit_setup(grant, email="not an address")
    assert st == 400 and body["field"] == "email"
    st, body = w.submit_setup(grant, mail=False)
    assert st == 400 and body["field"] == "app_password"  # no mail settings yet: Gmail's
    assert w.smtp.messages == [] and owner.load() is None


# Submits setup with failing `mail` settings and checks the 502 of `kind`, that
# nothing was granted, that the draft keeps the address and only a password hash
# (0600), then fixes the settings without retyping the password and enrolls.
def _fails_then_fixed(w, grant, mail, kind):
    st, body = w.submit_setup(grant, mail=mail)
    assert st == 502 and body["reason"] == "mail" and body["kind"] == kind, body
    assert body["kept"] is True and "error" in body
    # Nothing granted, and what was entered is kept for the grant's life.
    assert owner.load() is None and w.get("/api/meta")[0] == 401
    st, page = w.setup(grant, "/api/setup/status")
    assert page["draft"] == {"email": EMAIL, "new_email": "", "password_saved": True}
    assert page["pending"] is None
    draft = access_setup.draft_path().read_text(encoding="utf-8")
    assert PASSWORD not in draft and "scrypt$" in draft
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(access_setup.draft_path().stat().st_mode) == 0o600
    # Fixed settings, the password left out (it is kept): the code goes out.
    st, sent = w.setup(grant, "/api/setup/owner", {"email": EMAIL, "mail": w.mail_settings()})
    assert st == 200, sent
    st, _done = w.setup(grant, "/api/setup/verify",
                       {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and passwords.verify(PASSWORD, owner.load().password_hash)


# Checks a refused SMTP login through _fails_then_fixed.
def test_a_refused_mail_login_keeps_progress_and_grants_nothing(auth):
    w = auth
    _fails_then_fixed(w, w.grant(), w.mail_settings(password="the-wrong-app-password"), "auth")


# Checks a refused SMTP connection through _fails_then_fixed.
def test_a_refused_connection_keeps_progress_and_grants_nothing(auth):
    w = auth
    _fails_then_fixed(w, w.grant(), w.mail_settings(port=closed_port()), "connect")


# Checks that a refused recipient answers 502 "recipient", that the mail settings no
# code went out with are not saved, and that a retry with them, without retyping the
# password, succeeds.
def test_a_refused_recipient_is_reported(auth):
    w = auth
    w.smtp.refuse_recipients.add(EMAIL)
    grant = w.grant()
    st, body = w.submit_setup(grant)
    assert st == 502 and body["kind"] == "recipient"
    assert not config.mail_ready() and not config.smtp_password(), "nothing was saved"
    w.smtp.refuse_recipients.clear()
    st, _sent = w.setup(grant, "/api/setup/owner", {"email": EMAIL, "mail": w.mail_settings()})
    assert st == 200
    assert config.load().mail.host == "127.0.0.1" and config.smtp_password() == w.smtp.password


# Proves that a server restart keeps the draft but ends the pending code (410), and
# sending again enrolls without retyping.
def test_a_restart_mid_enrollment_keeps_progress_but_not_the_code(auth):
    w = auth
    grant = w.grant()
    st, sent = w.submit_setup(grant)
    old_code = w.smtp.code_for(EMAIL)
    w.restart()
    st, page = w.setup(grant, "/api/setup/status")
    assert st == 200 and page["draft"]["email"] == EMAIL and page["draft"]["password_saved"]
    assert page["mail"]["ready"] is True and page["pending"] is None
    st, _body = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": old_code})
    assert st == 410 and owner.load() is None
    # Send again: nothing is retyped.
    st, again = w.setup(grant, "/api/setup/owner", {"email": EMAIL})
    assert st == 200
    st, _done = w.setup(grant, "/api/setup/verify",
                       {"pending": again["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and passwords.verify(PASSWORD, owner.load().password_hash)


# Proves that during setup a resend inside the cooldown gets 429, wrong codes run
# out the tries, and the right code afterwards gets 410 with no owner.
def test_wrong_codes_and_resends_are_limited_during_setup(auth):
    w = auth
    grant = w.grant()
    st, sent = w.submit_setup(grant)
    st, body = w.setup(grant, "/api/setup/resend", {"pending": sent["pending"]})
    assert st == 429 and body["reason"] == "cooldown" and body["retry_in"] > 0
    w.clock.advance(31)
    st, again = w.setup(grant, "/api/setup/resend", {"pending": sent["pending"]})
    assert st == 200 and again["sent"] is True
    first = w.smtp.code_for(EMAIL)
    for n in range(4):
        st, body = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"],
                                                        "code": "000000" if first != "000000"
                                                        else "111111"})
        assert st == 401 and body["reason"] == "code"
    st, body = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": "999999"
                                                    if first != "999999" else "888888"})
    assert st == 429 and body["reason"] == "attempts"
    st, body = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": first})
    assert st == 410 and owner.load() is None


# Proves that the mail credential is only in its 0600 file, not in the settings
# file or the setup status answer.
def test_settings_file_holds_no_credential_and_the_status_none(auth):
    w = auth
    grant = w.grant()
    w.submit_setup(grant)
    text = config.config_path().read_text(encoding="utf-8")
    assert w.smtp.password not in text
    assert config.smtp_password_path().read_text(encoding="utf-8") == w.smtp.password
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(config.smtp_password_path().stat().st_mode) == 0o600
    _st, page = w.setup(grant, "/api/setup/status")
    assert w.smtp.password not in json.dumps(page) and page["mail"]["password_saved"] is True
