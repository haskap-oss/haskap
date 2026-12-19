# tests/access/test_owner_auth_gmail.py
# Purpose: Checks the first owner's setup through Gmail, and sign-in afterwards,
#   on the real UI server.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Uses an SMTP stand-in that answers as Gmail does (the `gmail` fixture of
# tests/support/owner_auth_world.py): 535 for a wrong app password, 534 for an
# account's normal password, and a refused connection. The first-run form takes
# the Gmail address, a Haskap password and a Gmail app password; Google's server
# settings are fixed. Boundaries checked: a failed delivery grants nothing, names
# the field to fix and keeps what was valid; the app password is saved (0600) only
# once Gmail accepted it; ./setup.sh run again continues an unfinished setup; a
# saved app password that stops working is replaced at sign-in only by the browser
# that gave the right password, and only once the code it carried is entered.

from __future__ import annotations

import json
import os
import stat
import time

import pytest

from harness.access import config, mail_presets, owner, passwords
from harness.access import setup as access_setup
from tests.support import owner_auth_world
from tests.support.owner_auth_world import (
    APP_PASSWORD,
    APP_PASSWORD_SAVED,
    GMAIL,
    GOOGLE_PASSWORD,
    PASSWORD,
    call,
)
from tests.support.smtp_standin import closed_port

gmail = owner_auth_world.gmail
auth = owner_auth_world.auth


# Enters the code sent to `address` for a pending setup.
# Returns: the verify answer's body.
# Errors: AssertionError when verification does not answer 200.
def _finish(w, grant, sent, address=GMAIL):
    st, done = w.setup(grant, "/api/setup/verify",
                       {"pending": sent["pending"], "code": w.smtp.code_for(address)})
    assert st == 200, done
    return done


# Asserts that no owner exists and the app answers 401.
def _nothing_granted(w):
    assert owner.load() is None
    assert w.get("/api/meta")[0] == 401


# Proves the Gmail first run: login as the owner's address with the app password,
# the code sent from and to that address, nothing granted before the code, fixed
# Gmail settings saved, and the app password only in its 0600 file.
def test_the_gmail_form_enrolls_the_owner_with_one_address(gmail):
    w = gmail
    grant = w.grant()
    st, page = w.setup(grant, "/api/setup/status")
    assert st == 200 and page["mode"] == "first_run" and page["kept_mail"] is None
    assert page["gmail"]["saved_for"] == ""
    st, sent = w.submit_gmail(grant)
    assert st == 200, sent
    # Signed in to Gmail as the owner's address with the app password (its
    # spaces dropped), and the code went from that address to that address.
    assert w.smtp.logins == [GMAIL]
    msg = w.smtp.to(GMAIL)[-1]
    assert msg["to"] == [GMAIL] and f"From: {GMAIL}" in msg["raw"]
    _nothing_granted(w)
    done = _finish(w, grant, sent)
    me = owner.load()
    assert done["enrolled"] and me.email == GMAIL and passwords.verify(PASSWORD, me.password_hash)
    assert w.get("/api/meta", done["session"])[0] == 200
    m = config.load().mail
    assert (m.preset, m.host, m.port, m.security, m.sender, m.username) == (
        "gmail", "smtp.gmail.com", 465, "tls", GMAIL, GMAIL)
    # The app password: only in its own 0600 file, nowhere else.
    assert config.smtp_password_path().read_text(encoding="utf-8") == APP_PASSWORD_SAVED
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(config.smtp_password_path().stat().st_mode) == 0o600
    for path in (config.config_path(), owner.owner_path()):
        assert APP_PASSWORD_SAVED not in path.read_text(encoding="utf-8")
    assert access_setup.check(grant) == "" and not access_setup.draft_path().exists()


# Proves that a wrong app password is refused on its field and not saved, the
# address and password hash are kept, and a new app password alone then enrolls.
def test_a_wrong_app_password_is_refused_on_its_field_then_a_new_one_works(gmail):
    w = gmail
    grant = w.grant()
    st, body = w.submit_gmail(grant, app_password="wxyz wxyz wxyz wxyz")
    assert st == 502 and body["kind"] == "auth" and body["field"] == "app_password", body
    assert body["kept"] is True
    _nothing_granted(w)
    # The refused app password is not saved; the address and the password
    # (as its hash) are kept.
    assert not config.smtp_password_path().exists() and not config.mail_ready()
    st, page = w.setup(grant, "/api/setup/status")
    assert page["draft"]["email"] == GMAIL and page["draft"]["password_saved"]
    assert PASSWORD not in access_setup.draft_path().read_text(encoding="utf-8")
    # Only a new app password: the Haskap password is not typed again.
    st, sent = w.submit_gmail(grant, password=None)
    assert st == 200, sent
    _finish(w, grant, sent)
    assert passwords.verify(PASSWORD, owner.load().password_hash)


# Checks that an account's normal password answers app_password_required with the
# app-password help text and saves nothing.
def test_an_account_that_takes_only_an_app_password_gets_an_actionable_error(gmail):
    w = gmail
    grant = w.grant()
    st, body = w.submit_gmail(grant, app_password=GOOGLE_PASSWORD)
    assert st == 502 and body["kind"] == "app_password_required", body
    assert body["field"] == "app_password"
    assert "2-Step Verification" in body["error"]
    assert body["error"] == mail_presets.APP_PASSWORDS_UNAVAILABLE, "the app-password help, nothing else"
    assert not config.smtp_password_path().exists()
    _nothing_granted(w)


# Proves that unreachable Gmail grants nothing, saves no app password and keeps the
# app locked, and that setup completes once Gmail is reachable.
def test_unreachable_gmail_keeps_access_closed_and_nothing_saved(gmail, monkeypatch):
    w = gmail
    monkeypatch.setenv("HASKAP_GMAIL_SMTP_STANDIN", f"127.0.0.1:{closed_port()}")
    grant = w.grant()
    st, body = w.submit_gmail(grant)
    assert st == 502 and body["kind"] == "connect" and body["field"] == "", body
    _nothing_granted(w)
    assert not config.smtp_password_path().exists()
    for path in ("/api/meta", "/api/conversations", "/api/providers"):
        assert w.get(path)[0] == 401
    monkeypatch.setenv(*w.smtp.gmail_env())
    st, sent = w.submit_gmail(grant, password=None)
    assert st == 200, sent
    _finish(w, grant, sent)


# Checks that an Outlook address is refused on its field without mail, while a
# Google Workspace address signs in to Gmail.
def test_an_address_of_another_mail_service_is_refused_a_workspace_one_is_not(gmail):
    w = gmail
    grant = w.grant()
    st, body = w.submit_gmail(grant, email="someone@outlook.com")
    assert st == 400 and body["field"] == "email" and w.smtp.messages == []
    # A Google Workspace domain signs in to Gmail the same way.
    w.smtp.username = "owner@workspace-example.org"
    st, sent = w.submit_gmail(grant, email="owner@workspace-example.org")
    assert st == 200, sent
    assert w.smtp.logins[-1] == "owner@workspace-example.org"


# Checks that a missing app password and weak Haskap passwords are refused on
# their fields with nothing sent or enrolled.
def test_the_form_needs_an_app_password_and_a_strong_password(gmail):
    w = gmail
    grant = w.grant()
    st, body = w.submit_gmail(grant, app_password=None)
    assert st == 400 and body["field"] == "app_password"
    st, body = w.submit_gmail(grant, password="short")
    assert st == 400 and body["field"] == "password"
    st, body = w.submit_gmail(grant, password="password12345678")
    assert st == 400 and body["field"] == "password"
    assert w.smtp.messages == [] and owner.load() is None


# Proves that a restart ends the pending code (410) but keeps the draft and saved
# app password, so setup resends and completes with nothing retyped.
def test_a_restart_mid_setup_resumes_without_retyping(gmail):
    w = gmail
    grant = w.grant()
    st, sent = w.submit_gmail(grant)
    old = w.smtp.code_for(GMAIL)
    w.restart()
    st, page = w.setup(grant, "/api/setup/status")
    assert st == 200 and page["pending"] is None
    assert page["draft"]["email"] == GMAIL and page["gmail"]["saved_for"] == GMAIL
    assert w.setup(grant, "/api/setup/verify", {"pending": sent["pending"], "code": old})[0] == 410
    # Send again with nothing retyped: the kept password, the saved app password.
    st, again = w.submit_gmail(grant, password=None, app_password=None)
    assert st == 200, again
    _finish(w, grant, again)
    assert owner.load().email == GMAIL


# Checks that a new grant (as ./setup.sh run again makes) replaces the old one and
# continues the unfinished draft to enrollment.
def test_setup_sh_again_continues_an_unfinished_setup(gmail):
    w = gmail
    first = w.grant()
    st, _ = w.submit_gmail(first, app_password="wxyz wxyz wxyz wxyz")
    assert st == 502 and access_setup.resumable()
    second = w.grant()                     # what ./setup.sh does when run again
    assert w.setup(first, "/api/setup/status")[0] == 403
    st, page = w.setup(second, "/api/setup/status")
    assert page["draft"]["email"] == GMAIL and page["draft"]["password_saved"]
    st, sent = w.submit_gmail(second, password=None)
    assert st == 200, sent
    _finish(w, second, sent)
    assert passwords.verify(PASSWORD, owner.load().password_hash)


# Checks that a draft older than DRAFT_SECONDS is not carried to a new grant.
def test_an_old_unfinished_setup_is_not_carried_over(gmail):
    w = gmail
    first = w.grant()
    w.submit_gmail(first, app_password="wxyz wxyz wxyz wxyz")
    later = time.time() + access_setup.DRAFT_SECONDS + 60
    second = access_setup.begin(now=later).token
    assert access_setup.draft(second) == {}


# Proves that after enrollment and a restart there is no second enrollment, sign-in
# needs the password and the right code, and other accounts or wrong passwords get
# the same refusal with no code and no repair offer.
def test_enrolled_then_restarted_signs_in_with_password_and_code_only(gmail):
    w = gmail
    grant = w.grant()
    st, sent = w.submit_gmail(grant)
    _finish(w, grant, sent)
    w.restart()
    st, status = w.get("/api/auth/status")
    assert status["ready"] is True and status["owner"] is True
    with pytest.raises(access_setup.SetupError):
        access_setup.begin()               # no second enrollment
    st, pending = w.password(email=GMAIL)
    assert st == 200 and "repair" not in pending
    # A wrong code first: refused, nothing opens.
    right = w.smtp.code_for(GMAIL)
    st, body = w.code(pending, "000000" if right != "000000" else "111111")
    assert st == 401 and body["reason"] == "code"
    st, done = w.code(pending, right)
    assert st == 200 and w.get("/api/meta", done["session"])[0] == 200
    # Another account: the same refusal as a wrong password, and no code.
    before = len(w.smtp.messages)
    st, body = w.password(email="someone.else@gmail.com", password="their own long password 7")
    assert st == 401 and body["reason"] == "wrong" and len(w.smtp.messages) == before
    st, body = w.password(email=GMAIL, password="not the owner password 1")
    assert st == 401 and "repair" not in body


# Enrolls the owner through the Gmail form.
# Returns: the new session id.
def _enroll_gmail(w):
    grant = w.grant()
    st, sent = w.submit_gmail(grant)
    assert st == 200, sent
    return _finish(w, grant, sent)["session"]


# Proves the app-password repair boundary: a failing saved app password holds the
# sign-in with no code sent; another browser cannot repair it; a wrong new one is
# refused; the right one sends a code to the stored address and is saved only
# after that code is entered.
def test_a_revoked_app_password_is_repaired_at_sign_in_by_the_owner_only(gmail):
    w = gmail
    _enroll_gmail(w)
    # The owner revoked the app password at Google and made a new one.
    w.smtp.password = "qrstqrstqrstqrst"
    before = len(w.smtp.messages)
    st, held = w.password(email=GMAIL)
    assert st == 502 and held["reason"] == "mail" and held["kind"] == "auth", held
    assert held["repair"] == {"from": "h***t@gmail.com"} and held["pending"] and held["binding"]
    assert len(w.smtp.messages) == before            # no code went anywhere
    # Held: no code can be entered or resent, and nothing opens.
    assert w.code(held, "123456")[0] == 409
    st, _, _ = call(w.base, "/api/auth/resend", method="POST",
                    body={"pending": held["pending"], "binding": held["binding"]})
    assert st in (409, 429)

    # Posts an app-password repair for the held sign-in, with its binding unless one is
    # given.
    # Returns: (status, body).
    def repair(app_password, binding=None):
        st, out, _ = call(w.base, "/api/auth/repair", method="POST",
                          body={"pending": held["pending"], "app_password": app_password,
                                "binding": held["binding"] if binding is None else binding})
        return st, out

    # Another browser (another binding) cannot use the held sign-in.
    assert repair("qrst qrst qrst qrst", binding="someone-elses")[0] == 403
    # A wrong one: refused on its field; the saved one is untouched.
    st, out = repair("zzzz zzzz zzzz zzzz")
    assert st == 502 and out["field"] == "app_password" and out["kind"] == "auth"
    assert config.smtp_password() == APP_PASSWORD_SAVED
    # The right one: a code to the stored owner address, from the saved Gmail account.
    st, view = repair("qrst qrst qrst qrst")
    assert st == 200 and view["sent_to"] == [{"role": "owner", "address": "h***t@gmail.com"}]
    assert w.smtp.messages[-1]["to"] == [GMAIL]
    assert config.smtp_password() == APP_PASSWORD_SAVED    # not saved before the code
    st, done = w.code(held, w.smtp.code_for(GMAIL))
    assert st == 200 and done["session"]
    assert config.smtp_password() == "qrstqrstqrstqrst"
    assert config.load().mail.sender == GMAIL


# Proves that someone with only the password can request a repair but, without the
# code from the owner's inbox, saves nothing.
def test_a_password_alone_cannot_change_the_mail_settings(gmail):
    w = gmail
    _enroll_gmail(w)
    w.smtp.password = "qrstqrstqrstqrst"
    st, held = w.password(email=GMAIL)
    st, _out, _ = call(w.base, "/api/auth/repair", method="POST",
                       body={"pending": held["pending"], "binding": held["binding"],
                             "app_password": "qrst qrst qrst qrst"})
    assert st == 200
    # Whoever has only the password never enters the code: nothing is saved,
    # nothing opens, and the code went to the owner's own inbox.
    assert config.smtp_password() == APP_PASSWORD_SAVED
    assert w.smtp.messages[-1]["to"] == [GMAIL]
    assert owner.load().email == GMAIL


# Checks that an owner on another mail service signs in as before, and that when it
# fails no Gmail repair is offered (409 no_repair) and nothing changes.
def test_an_owner_with_another_mail_service_keeps_it(auth):
    w = auth
    sid = w.enroll()                       # set up with another mail server (the stand-in)
    before = config.load().mail
    assert before.preset == "other"
    # Signing in works as before; no Gmail anywhere.
    assert w.sign_in()
    # When that service fails, the sign-in page offers no Gmail repair: the
    # terminal's recovery is the way.
    w.smtp.refuse_auth = True
    st, body = w.password()
    assert st == 502 and "repair" not in body and "pending" not in body
    st, out, _ = call(w.base, "/api/auth/repair", method="POST",
                      body={"pending": "x", "binding": "y", "app_password": "abcdabcdabcdabcd"})
    assert st == 409 and out["reason"] == "no_repair"
    assert config.load().mail == before and w.get("/api/meta", sid)[0] == 200


# Checks that a first run offers to keep another service's working settings and,
# without an app password, enrolls with them unchanged.
def test_a_first_run_keeps_another_services_working_settings(auth):
    w = auth
    w.smtp.configure()
    before = config.load().mail
    grant = w.grant()
    st, page = w.setup(grant, "/api/setup/status")
    assert page["kept_mail"]["sender"] == before.sender
    st, sent = w.submit_gmail(grant, email=owner_auth_world.EMAIL, app_password=None)
    assert st == 200, sent
    _finish(w, grant, sent, owner_auth_world.EMAIL)
    assert config.load().mail == before


# Checks that no setup link and a replaced one both answer 403 but with different
# reasons and messages.
def test_setup_without_a_link_and_with_a_spent_one_say_different_things(gmail):
    w = gmail
    st, none = w.setup("", "/api/setup/status")
    grant = w.grant()
    w.grant()                               # replaced
    st2, old = w.setup(grant, "/api/setup/status")
    assert st == st2 == 403
    assert none["reason"] == "no_link" and old["reason"] == "setup_closed"
    assert none["error"] != old["error"]


# Proves that the app password, typed or saved, appears in no answer, no access
# status and no log.
def test_no_app_password_in_answers_logs_or_the_status(gmail, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    w = gmail
    grant = w.grant()
    _st, sent = w.submit_gmail(grant)
    _st, page = w.setup(grant, "/api/setup/status")
    text = json.dumps(page) + json.dumps(sent) + json.dumps(config.status())
    assert APP_PASSWORD_SAVED not in text and APP_PASSWORD not in text
    assert APP_PASSWORD_SAVED not in caplog.text and APP_PASSWORD not in caplog.text
