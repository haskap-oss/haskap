# adapters/_shared/shown_address.py
# Purpose: What the person reads in a question about their own browser is what is done there: an address with its host
#   spelled as the browser opens it, never in letters that only look like another site's, and no character that hides
#   or turns round the rest.
# Used by: adapters/browser_use_adapter/person_chrome.py, adapters/jcode_adapter/person_browser.py,
#   tests/entries/test_browser_use_own_chrome.py, tests/entries/test_jcode_person_browser.py.

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote, unquote, urlsplit

# Characters nobody sees, or that turn the order of the others (a tab and a line's end are seen).
UNSEEN = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]")


# An address of the web as a browser reads one: also of a page's source, with any number of slashes.
_WEB = re.compile(r"((?:view-source:[\x00-\x20]*)+)?(https?):", re.IGNORECASE)
_HOST = re.compile(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})*\.?|\[[0-9a-f:.]+\]")


# Returns: The site of address ``url`` (its host), "" for none, for a page of the browser's own and for an address that
#   browsers read otherwise than Python does ("\\" is "/" to them, and white space nothing), which ``spelled`` has none of.
def site(url) -> str:
    found = re.match(r"https?://([^/?#]*)", url, re.IGNORECASE) if isinstance(url, str) else None
    if found is None or re.search(r"[\\\s\x00-\x1f\x7f]", found[1]):
        return ""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


# Returns: Address ``url`` as a browser reads it (the WHATWG's URL standard), so that what is shown, judged and opened is
#   one address: its host in plain letters, as an address line has one that could be taken for another's (a Cyrillic "a"
#   in "paypal.com": xn--pypal-4ve.com), right after the "//" and a name to sign in with. One that is none of the web's
#   is as it was.
# Errors: ValueError when its host is none.
def spelled(url: str) -> str:
    text = re.sub(r"[\t\n\r]", "", url.strip("".join(map(chr, range(33)))))
    web = _WEB.match(text)
    if web is None:
        return url
    rest = re.match(r"([^?#]*)(.*)", text[web.end():], re.DOTALL)
    authority, slash, path = rest[1].replace("\\", "/").lstrip("/").partition("/")
    user, at, place = authority.rpartition("@")
    named = re.fullmatch(r"(\[[^\]]*\]|[^:]*)(:[0-9]*)?", place)
    if named is None:
        raise ValueError("its host is none")
    host = unicodedata.normalize("NFKC", UNSEEN.sub("", unquote(named[1])).replace("\u00ad", "")).lower().replace("\u3002", ".")
    host = ".".join(x if x.isascii() else "xn--" + x.encode("punycode").decode("ascii") for x in host.split("."))
    if not _HOST.fullmatch(host):
        raise ValueError("its host is none")
    # (What stands before the "@", as browsers send it on.)
    user = re.sub(r"[\s\x00-\x1f\x7f\[\]]", lambda m: quote(m[0]), user)
    return f"{'view-source:' if web[1] else ''}{web[2].lower()}://{user}{at}{host}{named[2] or ''}" + \
        re.sub(r"[\s\x00-\x1f\x7f]", lambda m: quote(m[0]), slash + path + rest[2])
