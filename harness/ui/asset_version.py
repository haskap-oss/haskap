# harness/ui/asset_version.py
# Purpose: Versions the page's asset URLs by content digest and chooses each asset response's cache policy.
# Used by: harness.ui.server.
#
# Every /assets/<name> and /favicon.ico reference in the served page (HTML, inline CSS
# and inline scripts) that names a served file is rewritten to "...?v=<digest>", the
# first 12 hex digits of the file's SHA-256, so a replaced file gets a new URL (a file the
# server derives, such as a favicon rendered from the logo's SVG, carries the version it is
# given: the SVG's digest, harness.ui.brand.digest). A
# request whose v is the current digest is cached as immutable for a year; any other
# asset request gets no-cache and an ETag, so the browser revalidates and gets 304
# when nothing changed. Digests are cached by (size, mtime) per path, so a file
# replaced while the server runs is hashed again.

from __future__ import annotations

import hashlib
import re
from pathlib import Path

_cache: dict[Path, tuple[tuple[int, int], str]] = {}

IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"


# Returns the first 12 hex digits of path's SHA-256, cached per path by (size, mtime_ns).
# Errors: OSError (through Path.stat / read_bytes) when the file cannot be read.
# Side effects: Updates the module-level digest cache.
def digest(path: Path) -> str:
    st = path.stat()
    key = (st.st_size, st.st_mtime_ns)
    hit = _cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    value = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    _cache[path] = (key, value)
    return value


# A reference to an asset: after a quote or ``url(``, up to the closing
# quote or parenthesis; an existing query is left alone.
_REF = re.compile(rb"""(?<=["'(])(/favicon\.ico|/assets/[A-Za-z0-9._/-]+)(?=["')])""")


# Adds "?v=<digest>" to each asset reference in page whose name is a key of files
# ("favicon.ico" for /favicon.ico), or "?v=<version>" for a name in versions (a derived
# asset: {name: version}); other references are left unchanged.
# Returns: the rewritten page bytes.
# Errors: OSError through digest when a named file cannot be read.
def versioned(page: bytes, files: dict[str, Path], versions: dict[str, str] | None = None) -> bytes:
    # Rewrites one matched reference, or returns it unchanged when files has no such name.
    def one(m: re.Match) -> bytes:
        ref = m.group(1).decode()
        name = "favicon.ico" if ref == "/favicon.ico" else ref[len("/assets/"):]
        path = files.get(name)
        v = digest(path) if path is not None else (versions or {}).get(name)
        if v is None:
            return m.group(0)
        return (ref + "?v=" + v).encode()
    return _REF.sub(one, page)


# Returns (Cache-Control, ETag) for a request for path that named version query_v
# ("" when none): immutable when query_v is the current digest, else no-cache.
# Errors: OSError through digest.
def cache_policy(path: Path, query_v: str) -> tuple[str, str]:
    return policy(digest(path), query_v)


# Returns (Cache-Control, ETag) for a request that named version query_v ("" when none) of
# an asset whose current version is v: immutable when they match, else no-cache.
def policy(v: str, query_v: str) -> tuple[str, str]:
    return (IMMUTABLE if query_v == v else REVALIDATE), '"' + v + '"'
