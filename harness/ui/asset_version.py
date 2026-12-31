# harness/ui/asset_version.py
# Purpose: Versions the page's asset URLs by content digest and chooses each asset response's cache policy.
# Used by: harness.ui.server.
#
# Every /assets/<name> and /favicon.ico reference in the served page (HTML, inline CSS
# and the page's scripts) that names a served file is rewritten to "...?v=<digest>", the
# first 12 hex digits of the file's SHA-256, so a replaced file gets a new URL (a file the
# server derives, such as a favicon rendered from the logo's SVG, carries the version it is
# given: the SVG's digest, harness.ui.brand.digest). A
# request whose v is the current digest is cached as immutable for a year; any other
# asset request gets no-cache and an ETag, so the browser revalidates and gets 304
# when nothing changed. Digests are cached by (size, mtime) per path, so a file
# replaced while the server runs is hashed again.

from __future__ import annotations

from pathlib import Path

from harness.platform import native

_PAGE = native.part("page")

IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"


# Returns the first 12 hex digits of path's SHA-256, kept per path by its size and time.
# Errors: OSError when the file cannot be read.
def digest(path: Path) -> str:
    return _PAGE.digest(path)


# Adds "?v=<digest>" to each asset reference in page (after a quote or ``url(``, up to the closing
# quote or parenthesis; an existing query is left alone) whose name is a key of files
# ("favicon.ico" for /favicon.ico), or "?v=<version>" for a name in versions (a derived
# asset: {name: version}); other references are left unchanged.
# Returns: the rewritten page bytes.
# Errors: OSError when a named file cannot be read.
def versioned(page: bytes, files: dict[str, Path], versions: dict[str, str] | None = None) -> bytes:
    return _PAGE.versioned(page, files, versions or {})


# Returns (Cache-Control, ETag) for a request for path that named version query_v
# ("" when none): immutable when query_v is the current digest, else no-cache.
# Errors: OSError through digest.
def cache_policy(path: Path, query_v: str) -> tuple[str, str]:
    return policy(digest(path), query_v)


# Returns (Cache-Control, ETag) for a request that named version query_v ("" when none) of
# an asset whose current version is v: immutable when they match, else no-cache.
def policy(v: str, query_v: str) -> tuple[str, str]:
    return (IMMUTABLE if query_v == v else REVALIDATE), '"' + v + '"'
