# tests/security/test_kimi_signin_page.py
# Purpose: Checks which sign-in page Continue with Kimi passes on to the browser: an
#   https page, or plain http only on exactly a loopback host (localhost, 127.0.0.1, ::1)
#   with a port. A look-alike host, a missing port, a user name in the address or another
#   scheme is refused, for either address the Kimi Code CLI server names.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.subscription import kimi_server as ks
from harness.subscription import kimi_signin as si


# A pending sign-in as the CLI server answers it, with the given page addresses.
def _pending(complete: str, page: str | None = None) -> dict:
    out = {"status": "pending", "flow_id": "f1", "user_code": "ABCD-1234",
           "verification_uri_complete": complete, "expires_in": 600, "interval": 5}
    if page is not None:
        out["verification_uri"] = page
    return out


# Checks that the pages a real or stand-in sign-in uses are passed on as given.
@pytest.mark.parametrize("uri", [
    "https://www.kimi.com/code/authorize_device?user_code=ABCD-1234",
    "http://127.0.0.1:43211/device?user_code=ABCD-1234",
    "http://localhost:9/device",
    "http://[::1]:8080/device",
])
def test_an_https_or_loopback_page_with_a_port_is_passed_on(uri):
    got = si._flow(_pending(uri))
    assert got["verification_uri_complete"] == uri and got["verification_uri"] == uri


# Checks that every address that is not https and not exactly loopback with a port is
# refused (malformed), and nothing is passed on.
@pytest.mark.parametrize("uri", [
    "http://localhost.example:8080/device",
    "http://localhost.example/device",
    "http://127.0.0.1.attacker.test:80/device",
    "http://localhostattacker.test:80/",
    "http://localhost/device",
    "http://127.0.0.1/device",
    "http://127.0.0.1:80@attacker.test/device",
    "http://user:pw@127.0.0.1:80/device",
    "https://user@www.kimi.com/device",
    "http://127.0.0.1:99999/device",
    "http://[::2]:80/device",
    "http://attacker.test/?next=http://localhost:80",
    "https:///device",
    "javascript:alert(1)//http://localhost:80",
    "file:///etc/passwd",
    "ftp://127.0.0.1:21/",
    "",
])
def test_a_page_that_is_not_https_or_exact_loopback_is_refused(uri):
    with pytest.raises(ks.ServerError) as e:
        si._flow(_pending(uri))
    assert e.value.code == "malformed"


# Checks that the plain page address is checked as well as the complete one.
def test_a_look_alike_plain_page_beside_a_good_complete_one_is_refused():
    with pytest.raises(ks.ServerError):
        si._flow(_pending("https://www.kimi.com/code/authorize_device?user_code=A",
                          page="http://localhost.example:80/device"))
