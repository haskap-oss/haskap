# tests/access/test_owner_auth_existing.py
# Purpose: Checks changes to the owner's password and address, and what an earlier
#   version left behind.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Runs the real UI server with an SMTP stand-in (tests/support/owner_auth_world.py).
# A new password needs the current one and a code to the stored address; a new
# address needs a code to both addresses, so a password alone never moves the
# codes elsewhere. An owner an earlier version enrolled with Google sign-in is no
# owner, and its sessions open nothing. Mail settings of another version are not
# used, never converted, and kept aside, renamed, at the next save.

from __future__ import annotations

import hashlib
import json

import pytest

from harness.access import config, files, mailer, owner, passwords, sessions
from harness.access import setup as access_setup
from tests.support import owner_auth_world
from tests.support.owner_auth_world import EMAIL, PASSWORD, call

GOOGLE = {"sub": "109876543210987654321", "issuer": "https://accounts.google.com",
          "email": "owner@gmail.example"}
NEW_PASSWORD = "a different long passphrase 77"

auth = owner_auth_world.auth


# Writes an owner record as an earlier version did for a Google sign-in, and
# issues a session bound to that Google identity.
# Returns: the session id.
def _earlier_owner(w) -> str:
    files.write_json(owner.owner_path(), {"version": 1, "enrolled_at": 1_760_000_000.0,
                                          **GOOGLE})
    legacy_subject = hashlib.sha256(
        ("haskap-owner:" + GOOGLE["issuer"] + "\0" + GOOGLE["sub"]).encode()).hexdigest()
    sid, _ = sessions.default_store().issue(label="Firefox on Linux", subject=legacy_subject)
    return sid


# Writes access settings of the given version (None: no version key) pointing at the
# SMTP stand-in, and its password file.
def _mail_settings(w, version: int | None = config.VERSION) -> None:
    doc = {"client_id": "1234-old.apps.googleusercontent.com",
           "origins": ["http://127.0.0.1:8765"], "idle_days": 14.0, "max_age_days": 90.0,
           "mail": {"transport": "smtp", "sender": "haskap@example.org", "host": "127.0.0.1",
                    "port": w.smtp.port, "security": "none", "username": w.smtp.username,
                    "timeout": 20.0}}
    files.write_json(config.config_path(), doc if version is None else {**doc, "version": version})
    files.write_text(config.smtp_password_path(), w.smtp.password)


# Proves that a Google-enrolled owner record (no owner id, no password) is no
# owner: its session gets 401, status shows no owner, a sign-in as its address
# fails without mail, and the record is left unchanged.
def test_an_owner_record_from_google_sign_in_is_no_owner_and_its_sessions_count_for_nothing(auth):
    w = auth
    _mail_settings(w)
    assert config.mail_ready()
    sid = _earlier_owner(w)
    before = owner.owner_path().read_text(encoding="utf-8")
    assert owner.load() is None
    assert w.get("/api/meta", sid)[0] == 401
    status = w.get("/api/auth/status")[1]
    assert status["owner"] is False and status["signed_in"] is False
    st, _body = w.password(email=GOOGLE["email"], password="anything long enough")
    assert st != 200 and w.smtp.messages == []
    assert owner.owner_path().read_text(encoding="utf-8") == before


# Proves that recovery without an owner is only a first-run link, and that the
# setup owner route without the terminal's grant answers 403 once an owner exists.
def test_recovery_needs_the_terminal_and_an_owner(auth):
    w = auth
    # Without an owner a recovery link is a first-run link, nothing more.
    assert access_setup.begin(recover=True).mode == access_setup.FIRST_RUN
    w.enroll()
    st, _body, _ = call(w.base, "/api/setup/owner", method="POST",
                       body={"password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert st == 403


# Proves the password change boundary: a wrong current password sends nothing;
# the right one sends a code to the stored address, and the password changes only
# after that code is entered.
def test_a_password_change_needs_the_current_password_and_a_code(auth):
    w = auth
    sid = w.enroll()
    w.smtp.messages.clear()
    st, _body, _ = call(w.base, "/api/access/account", method="POST", session=sid,
                       body={"what": "password", "current_password": "wrong one",
                             "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert st == 401 and w.smtp.messages == []
    st, sent, _ = call(w.base, "/api/access/account", method="POST", session=sid,
                       body={"what": "password", "current_password": PASSWORD,
                             "new_password": NEW_PASSWORD, "confirm_password": NEW_PASSWORD})
    assert st == 200 and [m["to"] for m in w.smtp.messages] == [[EMAIL]]
    assert passwords.verify(PASSWORD, owner.load().password_hash)       # not yet
    st, _done, _ = call(w.base, "/api/access/account/verify", method="POST", session=sid,
                       body={"pending": sent["pending"], "code": w.smtp.code_for(EMAIL)})
    assert st == 200
    assert w.password()[0] == 401 and w.password(password=NEW_PASSWORD)[0] == 200


# Proves the address change boundary: codes go to both addresses, the new inbox's
# code alone cannot finish, both codes move the address, and later codes go there.
def test_an_address_change_needs_codes_from_both_addresses(auth):
    w = auth
    sid = w.enroll()
    w.smtp.messages.clear()
    attacker = "attacker@example.net"
    st, sent, _ = call(w.base, "/api/access/account", method="POST", session=sid,
                       body={"what": "email", "current_password": PASSWORD,
                             "new_email": attacker})
    assert st == 200
    assert sorted(m["to"][0] for m in w.smtp.messages) == [attacker, EMAIL]
    # Someone with the password and the new inbox, but not the owner's, cannot finish.
    st, _body, _ = call(w.base, "/api/access/account/verify", method="POST", session=sid,
                       body={"pending": sent["pending"], "code": "000000"
                             if w.smtp.code_for(EMAIL) != "000000" else "111111",
                             "new_code": w.smtp.code_for(attacker)})
    assert st == 401 and owner.load().email == EMAIL
    st, _done, _ = call(w.base, "/api/access/account/verify", method="POST", session=sid,
                       body={"pending": sent["pending"], "code": w.smtp.code_for(EMAIL),
                             "new_code": w.smtp.code_for(attacker)})
    assert st == 200 and owner.load().email == attacker
    # Codes go to the new address from now on.
    w.smtp.messages.clear()
    assert w.password(email=attacker)[0] == 200 and w.smtp.messages[-1]["to"] == [attacker]


# Proves that the account routes refuse without a session, whatever the body
# carries, and that a pending sign-in's binding is not a session for them.
def test_a_password_alone_cannot_change_anything(auth):
    w = auth
    w.enroll()
    # Without a session, the account routes refuse, whatever they carry.
    for path in ("/api/access/account", "/api/access/account/verify",
                 "/api/access/account/resend"):
        st, _, _ = call(w.base, path, method="POST",
                        body={"what": "email", "current_password": PASSWORD,
                              "new_email": "attacker@example.net"})
        assert st == 401
    # A pending sign-in's binding is not a session either.
    st, pending = w.password()
    st, _body, _ = call(w.base, "/api/access/account", method="POST", session=pending["binding"],
                       body={"what": "email", "current_password": PASSWORD,
                             "new_email": "attacker@example.net"})
    assert st == 401 and owner.load().email == EMAIL


# Proves that access settings saved by an unsupported development version (version 1,
# or no version) are not used: the defaults apply, the mail is not ready, every report
# says to set it again, and no code is mailed with them. The next save keeps the file
# aside, byte-identical and renamed, and writes only the new values (nothing converted).
@pytest.mark.parametrize("version", [1, None])
def test_mail_settings_of_another_version_are_refused_and_kept_aside(auth, version,
                                                                     monkeypatch):
    w = auth
    w.enroll()
    _mail_settings(w, version)
    original = config.config_path().read_bytes()
    cfg, notice = config.load_checked()
    assert cfg.unsupported and cfg.mail.transport == "" and notice == config.UNSUPPORTED
    assert not config.mail_ready() and config.problems()[0] == config.UNSUPPORTED
    assert config.status()["unsupported"] is True
    sent = len(w.smtp.messages)
    with monkeypatch.context() as m:
        m.delenv("HASKAP_LOCAL_ONLY", raising=False)
        with pytest.raises(mailer.MailError) as e:
            mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "config" and len(w.smtp.messages) == sent, "nothing is mailed"
    assert config.config_path().read_bytes() == original, "reading changes nothing"
    config.configure_sessions(idle_days=7)
    [kept] = config.config_path().parent.glob("access.json.unsupported-*")
    assert kept.read_bytes() == original
    now = json.loads(config.config_path().read_text(encoding="utf-8"))
    assert now["version"] == config.VERSION and now["idle_days"] == 7
    assert "client_id" not in now and "migrated_from" not in now
    assert now["mail"]["transport"] == "" and not config.load().unsupported


# Proves that a saved "outbox" transport is no way to send codes outside a local-only
# process: it reads as no mail service.
def test_an_outbox_transport_is_not_a_mail_service(auth, monkeypatch):
    files.write_json(config.config_path(), {"version": config.VERSION,
                                            "mail": {"transport": "outbox"}})
    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    assert config.mail_problems() == ["No mail service is set up to send sign-in codes."]
    del auth


# Checks that a hash stored with weaker scrypt parameters is replaced at the next
# correct sign-in (passwords.needs_rehash), a wrong password changes nothing, and
# no other field of the record changes.
def test_a_password_stored_under_weaker_parameters_is_stored_again_at_sign_in(auth):
    w = auth
    w.enroll()
    salt = b"s" * passwords.SALT_BYTES
    weak = (f"scrypt$14$8$1${passwords._b64(salt)}$"
            f"{passwords._b64(passwords._scrypt(PASSWORD, salt, 14, 8, 1))}")
    raw = json.loads(owner.owner_path().read_text(encoding="utf-8"))
    files.write_json(owner.owner_path(), {**raw, "password": weak})
    assert passwords.needs_rehash(weak) and passwords.verify(PASSWORD, weak)
    st, _ = w.password(password="not the owner's password 41")
    assert st == 401 and json.loads(owner.owner_path().read_text(encoding="utf-8"))["password"] == weak
    st, _ = w.password()
    assert st == 200
    now = json.loads(owner.owner_path().read_text(encoding="utf-8"))
    assert now["password"] != weak and not passwords.needs_rehash(now["password"])
    assert passwords.verify(PASSWORD, now["password"])
    assert {k: v for k, v in now.items() if k != "password"} == \
        {k: v for k, v in raw.items() if k != "password"}
