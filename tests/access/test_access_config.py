# tests/access/test_access_config.py
# Purpose: Checks the sign-in settings and the `harness access` commands.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Boundaries checked: the mail credential is kept in its own 0600 file, never in
# access.json, `status` or command output; no command takes a password, credential
# or code on its command line; every mail settings problem is named; session
# lifetimes are validated; sessions can be listed and revoked by device. The
# commands run through an argparse parser built by commands.register, as
# harness.cli does.

from __future__ import annotations

import argparse
import json
import os
import re
import stat

import pytest

from harness.access import commands, config, sessions
from tests.support import signin

CREDENTIAL = "app-password-config-test"


# Runs one `harness access ...` command line through a parser built by
# commands.register and returns the command's exit code.
def harness(*argv: str) -> int:
    parser = argparse.ArgumentParser(prog="harness")
    commands.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(list(argv))
    return args.func(args)


# Proves the mail credential boundary: the password is only in its 0600 file, not
# in access.json or `access status` output, and saving again without a password
# keeps it.
def test_the_mail_credential_is_kept_apart_and_never_shown(capsys):
    config.configure_mail(sender="me@example.org", host="smtp.example.org", port=465,
                          security="tls", username="me@example.org", password=CREDENTIAL,
                          preset="other")
    assert CREDENTIAL not in config.config_path().read_text(encoding="utf-8")
    assert config.smtp_password_path().read_text(encoding="utf-8") == CREDENTIAL
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(config.smtp_password_path().stat().st_mode) == 0o600
    assert harness("access", "status") == 0
    out = capsys.readouterr().out
    shown = json.loads(out)
    assert CREDENTIAL not in out and shown["settings"]["mail"]["password_saved"] is True
    assert shown["settings"]["mail"]["ready"] is True and shown["owner"]["enrolled"] is False
    # Saving again without a credential keeps the saved one.
    config.configure_mail(sender="me@example.org", host="smtp.example.org", port=465,
                          security="tls", username="me@example.org")
    assert config.smtp_password() == CREDENTIAL


# Checks that mail_problems names a missing service, server, sender, bad port and
# missing encryption, and that configure_mail with a username but no password
# raises ConfigError.
def test_each_mail_problem_is_named():
    assert config.mail_problems(config.MailSettings()) == [
        "No mail service is set up to send sign-in codes."]
    found = config.mail_problems(config.MailSettings(transport="smtp", host="", sender="x",
                                                     security="none", port=70000))
    assert any("server" in p for p in found) and any("sender" in p for p in found)
    assert any("70000" in p for p in found)
    found = config.mail_problems(config.MailSettings(transport="smtp", host="smtp.example.org",
                                                     sender="a@example.org", security="none"))
    assert any("without encryption" in p for p in found)
    with pytest.raises(config.ConfigError, match="password"):
        config.configure_mail(sender="a@example.org", host="smtp.example.org",
                              username="a@example.org")


# Proves that no `harness access` option (subcommands included) is named like a
# password, secret, code, token or key, so no secret reaches shell history or the
# process list.
def test_no_command_takes_a_secret_on_its_command_line():
    parser = argparse.ArgumentParser(prog="harness")
    commands.register(parser.add_subparsers(dest="command", required=True))
    seen = []

    # Collects the option strings of a parser and of every subparser below it.
    def walk(p):
        for a in p._actions:
            seen.extend(a.option_strings)
            if isinstance(getattr(a, "choices", None), dict):
                for sub in a.choices.values():
                    walk(sub)
    walk(parser)
    assert not [o for o in seen if re.search(r"pass|secret|code|token|key", o)]


# Checks that configure_sessions refuses an idle lifetime longer than the maximum
# age and saves valid lifetimes.
def test_session_lifetimes_are_validated():
    with pytest.raises(config.ConfigError, match="cannot be longer than the maximum"):
        config.configure_sessions(idle_days=30, max_age_days=7)
    cfg = config.configure_sessions(idle_days=7, max_age_days=30)
    assert (cfg.idle_days, cfg.max_age_days) == (7, 30)


# Proves the session listing boundary: `sessions list` shows the device label but
# not the session id; revoking an unknown device exits 2, revoking a listed device
# ends its session, and `--all` succeeds.
def test_sessions_list_and_revoke(capsys):
    sid = signin.owner_session(label="Chrome on Linux")
    assert harness("access", "sessions", "list") == 0
    out = capsys.readouterr().out
    device = out.split()[0]
    assert "Chrome on Linux" in out and sid not in out
    assert harness("access", "sessions", "revoke", "nope") == 2
    assert harness("access", "sessions", "revoke", device) == 0
    assert sessions.default_store().check(sid) is None
    assert harness("access", "sessions", "revoke", "--all") == 0
