# adapters/_shared/shown_address.py
# Purpose: What the person reads in a question about their own browser is what is done there: an address with its host
#   spelled as the browser opens it, never in letters that only look like another site's, and no character that hides
#   or turns round the rest.
# Used by: adapters/browser_use_adapter/person_chrome.py, adapters/jcode_adapter/person_browser.py,
#   tests/entries/test_browser_use_own_chrome.py, tests/entries/test_jcode_person_browser.py.

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote, urlsplit

# An address a browser reads in another way than Python does: it reads "\\" as "/" and drops white space, and a name
#   before "@" looks like the site.
TWO_WAYS = re.compile(r"[\\@\s\x00-\x1f\x7f]")
# Characters nobody sees, or that turn the order of the others (a tab and a line's end are seen).
UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")


# Returns: The site of address ``url`` (its host), "" for none, for a page of the browser's own and for an address read
#   in two ways.
def site(url) -> str:
    text = str(url or "")
    if not isinstance(url, str) or TWO_WAYS.search(text):
        return ""
    try:
        u = urlsplit(text)
        return (u.hostname or "") if u.scheme in ("http", "https") else ""
    except ValueError:
        return ""


# Returns: Address ``url`` with its host in plain letters, as a browser's address line has one that could be taken for
#   another's (a Cyrillic "a" in "paypal.com": xn--pypal-4ve.com); every other address as it is.
# Errors: ValueError when its host is none.
def spelled(url: str) -> str:
    u = urlsplit(url)
    host = u.hostname or ""
    if u.scheme not in ("http", "https") or TWO_WAYS.search(url) or (host.isascii() and "%" not in host):
        return url
    name = unicodedata.normalize("NFKC", UNSEEN.sub("", unquote(host)).replace("\u00ad", "")).lower().replace("\u3002", ".")
    name = ".".join(x if x.isascii() else "xn--" + x.encode("punycode").decode("ascii") for x in name.split("."))
    if not re.fullmatch(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*\.?", name):
        raise ValueError("its host is none")
    return u._replace(netloc=name + (f":{u.port}" if u.port else "")).geturl()
