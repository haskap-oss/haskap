# harness/access/__init__.py
# Purpose: Package for the owner's sign-in to the browser UI (owner, passwords, codes, sessions).
# Used by: harness.cli, harness.ui.server, harness.ui.setup_routes, harness.install,
#   harness.record.redaction, harness.setup_cli (through its modules).
#
# Only the owner signs in: with their email address and password, then a code
# emailed to the owner's stored address (login). Only then does the browser get
# a remembered, revocable session (sessions). A correct password alone opens
# nothing.
#
# The owner is enrolled once, through a setup link made in the terminal of the
# computer that runs Haskap (setup, owner); there is no user registration, and
# once an owner exists nothing makes another. passwords hashes the password
# (scrypt); mailer emails the code with the mail settings in config (for a new
# owner, their own Gmail account with an app password, mail_presets). web is
# what the UI server calls; commands is `harness access`. device_certs keeps the HTTPS
# gateway's device certificates: the gateway lets in only a browser with one, before the
# sign-in.
#
# This is separate from connecting model-provider accounts
# (harness.subscription): signing in says who may use this instance, not which
# provider account its roles run on.
