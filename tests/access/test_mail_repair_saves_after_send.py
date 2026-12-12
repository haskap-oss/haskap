# tests/access/test_mail_repair_saves_after_send.py
# Purpose: Checks that "Repair mail settings (advanced)" on a recovery link sends the first
#   code with the new settings before it saves anything (docs/install/access.md, Recovery).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs on the real UI server with the SMTP stand-in as the mail service
# (tests/support/owner_auth_world.py). A repair whose send fails leaves the working
# settings and their credential as they were, so sign-in codes still go out; a repair
# whose send succeeds is saved and used for the next code.

from __future__ import annotations

import email

from harness.access import config, owner, passwords
from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL
from tests.support.smtp_standin import closed_port

auth = owner_auth_world.auth

NEW_PASSWORD = "another horse battery staple 7"


# Returns: (the saved mail settings, the saved credential, access.json's text).
def _saved() -> tuple:
    return config.load().mail, config.smtp_password(), config.config_path().read_text(encoding="utf-8")


# A failed repair (refused login, refused connection) answers 502 and keeps the working
# mail settings, their credential and the owner as they were; sign-in codes still arrive.
def test_a_failed_mail_repair_keeps_the_working_settings(auth):
    w = auth
    w.enroll()
    before = _saved()
    for bad in (w.mail_settings(password="the-wrong-credential", sender="codes@example.org"),
                w.mail_settings(port=closed_port(), password="a-new-credential-123")):
        grant = w.grant(recover=True)
        st, body = w.submit_setup(grant, password=NEW_PASSWORD, mail=bad)
        assert st == 502 and body["reason"] == "mail", body
        assert _saved() == before, "a failed repair saved nothing"
    assert passwords.verify(owner_auth_world.PASSWORD, owner.load().password_hash)
    assert w.sign_in(), "codes still go out with the working settings"


# A repair whose first code went out is saved: the new sender and credential are what the
# next code is sent with, and the code it sent completes the recovery.
def test_a_mail_repair_that_sent_its_code_is_saved(auth):
    w = auth
    w.enroll()
    w.smtp.password = "the-new-credential-456"
    grant = w.grant(recover=True)
    st, sent = w.submit_setup(grant, password=NEW_PASSWORD, mail=w.mail_settings(
        sender="codes@example.org", password="the-new-credential-456"))
    assert st == 200, sent
    mail = config.load().mail
    assert mail.sender == "codes@example.org" and config.smtp_password() == "the-new-credential-456"
    st, done = w.setup(grant, "/api/setup/verify",
                       {"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200 and done["recovered"], done
    assert w.sign_in(password=NEW_PASSWORD)
    sent_from = email.message_from_string(w.smtp.messages[-1]["raw"])["From"]
    assert "codes@example.org" in sent_from, sent_from
