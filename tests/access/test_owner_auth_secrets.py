# tests/access/test_owner_auth_secrets.py
# Purpose: Checks that the owner's password, the mail credential, codes, bindings
#   and sessions stay secret, and checks the password hash, strength rules and
#   mail transport errors.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Boundaries checked: secrets are hashed or kept 0600, never logged or printed,
# never taken on a command line, and removed by harness.record.redaction from
# anything a person is shown or hands over. The mail transport runs against the
# SMTP stand-in.

from __future__ import annotations

import io
import json
import logging
import re
from contextlib import redirect_stderr, redirect_stdout

import pytest

from harness.access import commands, config, mailer, passwords
from harness.record import redaction
from tests.support import owner_auth_world, probes
from tests.support.owner_auth_world import EMAIL, PASSWORD
from tests.support.smtp_standin import SMTPStandin, closed_port

# ------------------------------------------------------------------ the password

auth = owner_auth_world.auth


# Checks that a password is stored as scrypt (log2 N 17, r 8, p 1) with a new salt
# each time, verifies only itself, and that garbage or oversized parameters do not
# verify.
def test_the_password_is_stored_as_scrypt_and_verifies():
    stored = passwords.hash_password(PASSWORD)
    kind, log_n, r, p, _salt, _digest = stored.split("$")
    assert (kind, log_n, r, p) == ("scrypt", "17", "8", "1") and PASSWORD not in stored
    assert passwords.verify(PASSWORD, stored) and not passwords.verify(PASSWORD + "x", stored)
    assert passwords.hash_password(PASSWORD) != stored            # a new salt each time
    assert not passwords.verify(PASSWORD, "garbage") and not passwords.needs_rehash(stored)
    assert not passwords.verify(PASSWORD, "scrypt$30$8$1$AAAA$AAAA")  # no huge parameters


# Checks that a stored hash whose parameters are in range but need more memory
# than hashlib allows verifies as False (no exception) and needs rehashing.
@pytest.mark.parametrize("params", ["18$8$1", "20$8$1", "17$32$1"])
def test_a_stored_hash_hashlib_cannot_compute_is_a_wrong_password_not_an_error(params):
    stored = f"scrypt${params}${passwords._b64(b'0' * 16)}${passwords._b64(b'0' * 32)}"
    assert passwords.verify(PASSWORD, stored) is False
    assert passwords.needs_rehash(stored)


# Checks that short, repetitive, common, numeric and address-based passwords have
# problems.
@pytest.mark.parametrize("weak", ["short", "aaaaaaaaaaaaaaaa", "password12345678",
                                  "123456789012345", "owner-mail-owner-x"])
def test_weak_passwords_are_refused(weak):
    assert passwords.problems(weak, email="owner-mail@example.org")


# Checks that the test passphrase has no strength problems.
def test_a_long_passphrase_is_accepted():
    assert passwords.problems(PASSWORD, email=EMAIL) == []


# ------------------------------------------------------------------ the mail transport

# Provides a running SMTP stand-in per test; closed afterwards.
@pytest.fixture
def smtp():
    s = SMTPStandin()
    yield s
    s.close()


# Checks that a code is delivered through SMTP with the sign-in link, and that
# refused authentication, a refused recipient and a closed port raise MailError
# of kinds auth, recipient and connect without the code or the credential in the
# message.
def test_mail_errors_say_what_to_fix(smtp):
    smtp.configure()
    assert mailer.send_code(EMAIL, "123456", "http://127.0.0.1:1") == "smtp"
    assert smtp.code_for(EMAIL) == "123456"
    msg = smtp.to(EMAIL)[-1]
    assert msg["subject"] == mailer.SUBJECT and "http://127.0.0.1:1" in msg["body"]
    smtp.refuse_auth = True
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "auth" and "123456" not in str(e.value)
    assert smtp.password not in str(e.value)
    smtp.refuse_auth = False
    smtp.refuse_recipients.add(EMAIL)
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "recipient"
    config.configure_mail(sender="haskap@example.org", host="127.0.0.1", port=closed_port(),
                          security="none", username=smtp.username)
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "connect"


# Checks that TLS against a plain SMTP port fails as tls or connect, and STARTTLS
# against a server that offers none fails as tls.
def test_a_tls_mismatch_is_named(smtp):
    # Port and server answer plain SMTP; TLS from the first byte cannot work.
    config.configure_mail(sender="haskap@example.org", host="127.0.0.1", port=smtp.port,
                          security="tls", username=smtp.username, password=smtp.password)
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind in ("tls", "connect")
    config.configure_mail(sender="haskap@example.org", host="127.0.0.1", port=smtp.port,
                          security="starttls", username=smtp.username)
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "tls"                     # the stand-in offers no STARTTLS


# Proves that a local-only process sends a code to the outbox even with a real
# mail server configured.
def test_a_local_only_process_never_reaches_a_real_mail_server():
    config.configure_mail(sender="haskap@example.org", host="smtp.gmail.com", port=465,
                          security="tls", username="haskap@example.org", password="app-pass")
    assert mailer.send_code(EMAIL, "654321") == "outbox"
    assert probes.outbox_messages()[-1]["to"] == EMAIL


# Checks that without mail settings and outside local-only mode send_code raises
# MailError of kind config.
def test_without_mail_settings_nothing_is_sent(monkeypatch):
    monkeypatch.delenv("HASKAP_LOCAL_ONLY", raising=False)
    with pytest.raises(mailer.MailError) as e:
        mailer.send_code(EMAIL, "123456")
    assert e.value.kind == "config"


# Proves that no mail preset carries a credential: presets hold only the listed
# descriptive keys.
def test_no_shared_mail_credential_ships():
    from harness.access import mail_presets

    for p in mail_presets.PRESETS:
        assert set(p) <= {"id", "name", "host", "port", "security", "username",
                          "password_label", "password_help", "help_url"}
        assert p["password_help"].count(". ") == 0 or p["password_help"].endswith(".")


# ------------------------------------------------------------------ never logged, never shown

# Proves that a whole enrollment and sign-in, `access status`, `sessions list` and
# the /api/access page never log, print or answer the password, mail credential,
# setup grant, codes, binding or session ids.
def test_no_secret_is_logged_printed_or_answered(auth, caplog):
    w = auth
    caplog.set_level(logging.DEBUG)
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        grant = w.grant()
        _, sent = w.submit_setup(grant)
        enroll_code = w.smtp.code_for(EMAIL)
        _, done = w.setup(grant, "/api/setup/verify", {"pending": sent["pending"],
                                                        "code": enroll_code})
        _, pending = w.password()
        code = w.smtp.code_for(EMAIL)
        _, signed = w.code(pending, code)
        commands.cmd_status(None)
        commands.cmd_sessions_list(None)
        _st, page = w.get("/api/access", signed["session"])
    secrets_ = [PASSWORD, w.smtp.password, grant, enroll_code, code, pending["binding"],
                done["session"], signed["session"]]
    logged = caplog.text + out.getvalue() + err.getvalue()
    for s in secrets_:
        assert s not in logged, s
    assert w.smtp.password not in json.dumps(page) and PASSWORD not in json.dumps(page)
    assert json.loads(_first_json(out.getvalue()))["owner"]["enrolled"] is True


# Returns the first balanced {...} block in `text`, or "{}" when it never closes.
# Errors: ValueError (from str.index) when `text` has no "{".
def _first_json(text: str) -> str:
    depth, start = 0, text.index("{")
    for i, ch in enumerate(text[start:], start):
        depth += ch == "{"
        depth -= ch == "}"
        if depth == 0:
            return text[start:i + 1]
    return "{}"


# Proves that no `harness access` option, subcommands included, is named like a
# password, secret, code or token.
def test_no_secret_is_taken_on_the_command_line():
    import argparse

    parser = argparse.ArgumentParser()
    commands.register(parser.add_subparsers())
    text = json.dumps([a.option_strings for a in _actions(parser)])
    assert not re.search(r"password|secret|code|token", text)


# Yields every argparse action of `parser` and of its subparsers, depth first.
def _actions(parser):
    for a in parser._actions:
        yield a
        for sub in (getattr(a, "choices", None) or {}).values() if isinstance(
                getattr(a, "choices", None), dict) else ():
            yield from _actions(sub)


# Proves that the redactor removes the password hash, the mail credential, the
# password fields, codes, a binding, a session header and a setup link from a
# record.
def test_the_redactor_removes_what_sign_in_handles(smtp):
    smtp.configure()
    stored = passwords.hash_password(PASSWORD)
    record = {"note": f"owner record {stored}", "smtp_password": smtp.password,
              "mail": f"login with {smtp.password} failed",
              "binding": "Zx8-binding-value-0123456789",
              "body": {"new_password": PASSWORD, "current_password": PASSWORD,
                       "confirm_password": PASSWORD, "code": "482913"},
              "message": "Your Haskap code is 482913.\n\nIt expires in 10 minutes.",
              "header": "X-Haskap-Session: abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG",
              "link": "http://127.0.0.1:8765/#setup=Zx8abcdefghijklmnopqrstuvwxyz0123"}
    clean = json.dumps(redaction.Redactor(redaction.known_secrets()).value(record))
    for s in (stored, smtp.password, PASSWORD, "482913", "Zx8-binding-value-0123456789",
              "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG", "Zx8abcdefghijklmnopqrstuvwxyz0123"):
        assert s not in clean, s


# Checks that known_secrets (used for the troubleshooting report and raw records)
# includes the mail credential, which has no recognisable shape, and that text
# holding it is cleaned.
def test_reports_know_the_mail_credential_to_remove_it(smtp):
    smtp.configure()
    assert smtp.password in redaction.known_secrets()
    text = f"smtplib said: (535, b'auth failed for {smtp.password}')"
    assert smtp.password not in redaction.Redactor(redaction.known_secrets()).text(text)


# A text that held nothing when it was read is read again as soon as Haskap knows a secret it did not know then, and
# a text with one is cleaned every time.
def test_a_text_read_before_is_cleaned_of_a_secret_known_since():
    said, later = "Wrote the notes of plum-orchard-kettle to outputs/notes.md", "plum-orchard-kettle"
    for _ in range(3):
        assert redaction.Redactor().free_text([said]) == [said]
        assert redaction.Redactor(["another-secret-value"]).free_text({"t": said}) == {"t": said}
        one = redaction.Redactor([later])
        assert later not in one.free_text([said])[0] and later not in one.text(said)
        assert one.counts == {"known_secret": 2}
    # (Digits stay or go by how it was asked, also right after it was asked the other way.)
    page = "Your log-in worked.\nThe page showed 482913 there"
    for _ in range(2):
        assert redaction.Redactor(sign_in_lines=True).text(page) == page.replace("482913", "[redacted code]")
        assert redaction.Redactor(sign_in_lines=True).text("the experiment code gave 482913") == "the experiment code gave 482913"
        assert redaction.Redactor().text("the experiment code gave 482913") == "the experiment code gave [redacted code]"
