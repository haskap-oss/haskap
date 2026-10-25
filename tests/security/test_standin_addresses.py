# tests/security/test_standin_addresses.py
# Purpose: Checks that a stand-in address in the environment is used only by a
#   local-only process (HASKAP_LOCAL_ONLY=1: the demo and the tests).
# Used by: pytest (scripts/run_tests.py collects it).
#
# A person's installation always speaks to the provider's own address, whatever
# variable is set: none of these can point a sign-in, a quota read or a sign-in
# code at another server.

from __future__ import annotations

import pytest

from harness.access import config as access_config
from harness.access import mailer
from harness.providers import quota_zai
from harness.subscription import openai_signin

STANDIN = "http://127.0.0.1:9251"


# Returns Gmail SMTP mail settings, the preset whose stand-in variable is tested.
def _gmail():
    return access_config.MailSettings(transport="smtp", host="smtp.gmail.com", preset="gmail",
                                      sender="owner@gmail.example")


# (variable, value, what reads it, the provider's own answer)
SEAMS = {
    "openai sign-in": ("HASKAP_OPENAI_AUTH_BASE", STANDIN, openai_signin.auth_base,
                       openai_signin.AUTH_BASE.rstrip("/")),
    "openai api": ("HASKAP_OPENAI_API_BASE", STANDIN, openai_signin.api_base,
                   openai_signin.API_BASE.rstrip("/")),
    "z.ai quota": ("HASKAP_ZAI_QUOTA_ORIGIN", STANDIN, quota_zai._origin, None),
    "gmail code": (mailer.GMAIL_STANDIN_ENV, "127.0.0.1:9252",
                   lambda: ":".join(map(str, mailer._gmail_standin(_gmail()) or ())), None),
}


# Boundary: each provider address read from the environment. With
# HASKAP_LOCAL_ONLY=1 the stand-in address is used; without it the same variable
# must be ignored and the reader returns the provider's own address or None.
@pytest.mark.parametrize("seam", SEAMS)
def test_a_standin_address_is_used_only_in_a_local_only_process(monkeypatch, seam):
    name, value, read, own = SEAMS[seam]
    monkeypatch.setenv(name, value)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    assert str(value).split("//")[-1] in str(read()), seam
    monkeypatch.delenv("HASKAP_LOCAL_ONLY")
    got = read()
    assert got is None or str(value).split("//")[-1] not in str(got), (seam, got)
    if own is not None:
        assert got == own
