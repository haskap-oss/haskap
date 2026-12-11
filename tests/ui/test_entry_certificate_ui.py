# tests/ui/test_entry_certificate_ui.py
# Purpose: Checks in a real Chrome a database account's Server certificate part of its Connect
#   pop-up (page/entry_setup.js entryAccountCertificate): Look up its certificate shows the whole
#   SHA-256 fingerprint the server showed, who it was issued to and by and until when, and only
#   then Trust this certificate, which keeps that fingerprint for the account's host and port;
#   the certificate trusted is shown in full with Forget it, which forgets it. The server looked
#   up is a stand-in (harness.entries.key_wire.server_certificate); nothing is reached.
# Used by: pytest (scripts/run_tests.py collects it). A browser test: run this file alone.

from __future__ import annotations

import pytest

from harness.entries import accounts, key_wire
from tests.support import signin
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

FP = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
SHOWN = ":".join(FP[i:i + 2] for i in range(0, 64, 2)).upper()
POP = ("const a = ((await api('/api/entry-accounts')).accounts || []).find(x => x.id === 'postgres');"
       " entryAccountPop(a, () => {});"
       " await until(() => document.querySelector('[data-part=entry-account-certificate]'), 10000);")
PART = "document.querySelector('[data-part=entry-account-certificate]')"


def test_a_server_certificate_is_shown_in_full_before_it_is_trusted(journey, tmp_path,
                                                                    monkeypatch):
    from tests.support.browser import Page

    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "cfg" / "entry-accounts.json")
    accounts.save("postgres", {"PGHOST": "db.example.org", "PGUSER": "me",
                               "PGPASSWORD": "stand-in-password-0123456789"})
    looked: list = []

    def certificate(protocol, host, port, cafile=None, timeout=10.0):
        looked.append((protocol, host, port))
        return {"sha256": FP, "checked": False, "subject": "CN=db.example.org",
                "issuer": "CN=db.example.org", "not_after": "2027-12-11"}

    monkeypatch.setattr(key_wire, "server_certificate", certificate)
    page = Page(tmp_path / "chrome")
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => typeof entryAccountPop === 'function' && typeof api === 'function', 30000);"
                " return 1")
        page.js(POP + " return 1")
        got = page.js(f"""const c = {PART};
            return {{text: c.innerText, trust: !!c.querySelector('[data-part=entry-account-certificate-trust]')}}""")
        # Nothing is trusted before it is looked up and shown.
        assert "Server certificate" in got["text"] and not got["trust"], got
        got = page.js(f"""const c = {PART};
            c.querySelector('[data-part=entry-account-certificate-look]').click();
            await until(() => c.querySelector('[data-part=entry-account-certificate-trust]'), 10000);
            return {{fp: c.querySelector('[data-part=entry-account-certificate-shown] [data-part=entry-account-certificate-sha256]').textContent,
                    text: c.innerText}}""")
        assert looked == [("postgres", "db.example.org", 5432)]
        assert got["fp"] == SHOWN, got
        assert "db.example.org:5432 shows this certificate (SHA-256):" in got["text"], got
        assert "Issued to CN=db.example.org by CN=db.example.org, until 2027-12-11." in got["text"]
        assert accounts.tls_pin("postgres") == ()
        got = page.js(f"""const c = {PART};
            c.querySelector('[data-part=entry-account-certificate-trust]').click();
            await until(() => c.querySelector('[data-part=entry-account-certificate-forget]'), 10000);
            return {{fp: c.querySelector('[data-part=entry-account-certificate-sha256]').textContent, text: c.innerText}}""")
        assert accounts.tls_pin("postgres") == ("db.example.org:5432", FP)
        assert got["fp"] == SHOWN and "You trust this certificate for db.example.org:5432" in got["text"], got
        page.js(f"""const c = {PART};
            c.querySelector('[data-part=entry-account-certificate-forget]').click();
            await until(() => c.querySelector('[data-part=entry-account-certificate-look]'), 10000);
            return 1""")
        assert accounts.tls_pin("postgres") == ()
        page.size(390, 844)
        assert not page.js("return document.documentElement.scrollWidth > innerWidth + 1")
        assert not page.errors, page.errors
    finally:
        page.close()
