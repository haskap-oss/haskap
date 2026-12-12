# harness/update_check.py
# Purpose: Says whether a newer Haskap release exists on GitHub, for a source installation
#   (./setup.sh, a git checkout): the latest published release against this installation's
#   version, with the release's page and the command that updates a checkout. Nothing is
#   installed or run here; the page only shows the answer.
# Used by: harness.ui.server (GET /api/update), page/updates.js (the sidebar's Update button and
#   Settings > System > Software update), tests/ui/test_update_check.py.
#
# One request to GitHub's public releases list (no token, no data about this computer sent but a
# fixed User-Agent), answered at most once every 12 hours (a failure is remembered for an hour);
# "Check for updates" may skip the memory, but not more than once a minute. Off when
# HASKAP_UPDATE_CHECK=0, and behind a desktop app (harness.runtime.desktop_host), which checks
# and installs its own updates.

from __future__ import annotations

import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

RELEASES_URL = "https://api.github.com/repos/haskap-oss/Haskap/releases?per_page=10"
RELEASES_PAGE = "https://github.com/haskap-oss/Haskap/releases"
COMMAND = "git pull --ff-only && ./setup.sh"
OK_TTL = 12 * 3600
FAIL_TTL = 3600
FORCE_GAP = 60
TIMEOUT = 10
MAX_BYTES = 1_000_000
ROOT = Path(__file__).resolve().parent.parent

_LOCK = threading.Lock()
# (when it was stored, ttl, answer) of the last fetch; when the last forced fetch was made.
_CACHE: list = []
_LAST_FORCE = [0.0]

# The same rules as the desktop app's updater (desktop/electron/updater.cjs parseVersion): ASCII
# digits only, no leading zeros, at most 9 digits a number, a pre-release of dot-separated
# [0-9A-Za-z-] parts and at most 64 characters, no build metadata.
_NUM = r"(0|[1-9][0-9]{0,8})"
_SEMVER = re.compile(
    rf"v?{_NUM}\.{_NUM}\.{_NUM}(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?", re.ASCII)
# A release's own page: .../releases/tag/<tag>, nothing else (no ".." segment, query or fragment).
# GitHub's own link uses the repository's name, haskap; Haskap is the same page.
_NOTES = re.compile(
    r"https://github\.com/haskap-oss/[Hh]askap/releases/tag/(?!\.+$)[A-Za-z0-9._+-]+")


# Returns: A sortable key for a version like v0.7.0-alpha.1 (semver precedence: a prerelease is
#   below its release, prerelease parts compare one by one, numbers below words, shorter
#   below longer), or None when it is not a version.
def version_key(text: str):
    m = _SEMVER.fullmatch(text if isinstance(text, str) else "")
    if not m or (m.group(4) and len(m.group(4)) > 64):
        return None
    core = tuple(int(m.group(i)) for i in (1, 2, 3))
    if m.group(4) is None:
        return core, (1,)
    parts = tuple((0, int(p), "") if p.isascii() and p.isdigit() else (1, 0, p) for p in m.group(4).split("."))
    return core, (0, parts)


# Marks that reverse the writing direction. A release's title is untrusted text drawn in the
# page, so these are dropped before it is shown.
_BIDI = dict.fromkeys(map(ord, "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
                                "\u2066\u2067\u2068\u2069"))


# Returns: A short plain sentence from a release's title or notes (markdown fences, links,
#   heading marks, tags and direction marks removed), cut on a word at ``limit`` characters,
#   or "".
def _plain(value, limit: int) -> str:
    text = value if isinstance(value, str) else ""
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"!\[[^\]\n]*\]\([^)]+\)", " ", text)
    text = re.sub(r"\[([^\]\n]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"<[^>\n]{0,300}>", " ", text)
    text = re.sub(r"^[#>*_\-\s]+", "", text, flags=re.MULTILINE)
    text = text.translate(_BIDI)
    text = re.sub(r"\s+", " ", text).strip()
    text = "".join(ch for ch in text if ch.isprintable())
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = head if text[limit:limit + 1] == " " else head.rsplit(" ", 1)[0]
    cut = cut.rstrip(".,;:")
    return (cut or head.rstrip()) + "…"


# Returns: (title, summary) for a release object. The title is its name when that name is not
#   just the tag; the summary is the start of its body.
def _blurb(release: dict) -> tuple[str, str]:
    tag = str(release.get("tag_name") or "").lstrip("v")
    title = _plain(release.get("name"), 120)
    if title.lower() in {tag.lower(), f"v{tag}".lower()}:
        title = ""
    return title, _plain(release.get("body"), 320)


# Returns: The release list's newest published release as (version without the v, html_url,
#   title, summary), drafts and tags that are not versions ignored, and pre-releases unless
#   ``prereleases`` (a stable Haskap is offered stable releases only, as the desktop app's
#   updater does); None when there is none.
def latest_release(releases, prereleases: bool = True) -> tuple[str, str, str, str] | None:
    best = None
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        tag = str(r.get("tag_name") or "")
        key = version_key(tag)
        if key is not None and not prereleases and (r.get("prerelease") or key[1] != (1,)):
            continue
        if key is not None and (best is None or key > best[0]):
            title, summary = _blurb(r)
            best = (key, tag.lstrip("v"), str(r.get("html_url") or ""), title, summary)
    return (best[1], best[2], best[3], best[4]) if best else None


# Returns: Whether the checkout root holds a .git directory (a worktree's file counts too).
def _is_checkout() -> bool:
    return (ROOT / ".git").exists()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _RateLimit(Exception):
    pass


# Returns: The releases list from GitHub (a list of objects).
# Errors: _RateLimit when GitHub says to wait; OSError/ValueError/TypeError otherwise
#   (network, a bad status, a bad body).
def _fetch() -> list:
    req = urllib.request.Request(RELEASES_URL, headers={
        "User-Agent": "Haskap-update-check", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read(MAX_BYTES)
    body = json.loads(raw.decode("utf-8"))
    if isinstance(body, dict) and "rate limit" in str(body.get("message") or "").lower():
        raise _RateLimit()
    if not isinstance(body, list):
        raise TypeError("GitHub's answer is not a release list")
    return body


# Returns: (kind, sentence) for a failed check. kind is rate_limit, tls, dns, timeout or other.
def _failure(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, _RateLimit):
        return "rate_limit", "GitHub's rate limit was reached."
    if isinstance(exc, urllib.error.HTTPError):
        try:
            raw = exc.read(4096).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - the body is only a hint
            raw = ""
        if exc.code == 429 or (exc.code == 403 and "rate limit" in raw.lower()):
            return "rate_limit", "GitHub's rate limit was reached."
        return "other", f"GitHub answered {exc.code}."
    reason = getattr(exc, "reason", exc)
    text = f"{type(exc).__name__}: {exc}"
    if isinstance(reason, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in text:
        return "tls", "The connection's certificate could not be verified."
    if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError):
        return "timeout", "GitHub did not answer in time."
    if isinstance(reason, socket.gaierror) or "name or service not known" in text.lower() \
            or "nodename nor servname" in text.lower():
        return "dns", "GitHub's name could not be looked up."
    return "other", text[:200]


def _wait(answer: dict, now: float) -> dict:
    if "error" not in answer or not _CACHE:
        return answer
    out = dict(answer)
    out["retry_in"] = max(0, int(_CACHE[0] + _CACHE[1] - now))
    out["force_in"] = max(0, int(FORCE_GAP - (now - _LAST_FORCE[0])))
    return out


# Returns: {enabled, current, latest, available, notes, title, summary, command, message,
#   checked_at}, or {enabled: False}. title and summary are the release's own name and the
#   start of its notes, so the page can show them without opening GitHub. When GitHub could
#   not be asked: {available: False, error, error_kind, retry_in, force_in}. error_kind is
#   rate_limit, tls, dns, timeout or other; retry_in is how long this answer is kept (seconds) and
#   force_in is how long until Check for updates will ask again. Never raises.
def check(force: bool = False) -> dict:
    from harness import VERSION_LABEL
    from harness.runtime import desktop_host

    if os.environ.get("HASKAP_UPDATE_CHECK") == "0" or desktop_host.kind():
        return {"enabled": False}
    now = time.monotonic()
    with _LOCK:
        if force and now - _LAST_FORCE[0] >= FORCE_GAP:
            _LAST_FORCE[0] = now
            _CACHE.clear()
        if _CACHE and now - _CACHE[0] < _CACHE[1]:
            return _wait(_CACHE[2], now)
        base = {"enabled": True, "current": VERSION_LABEL, "latest": "", "available": False,
                "notes": "", "title": "", "summary": "", "command": "", "message": "",
                "checked_at": _now()}
        try:
            cur_key = version_key(VERSION_LABEL)
            got = latest_release(_fetch(), prereleases=cur_key is None or cur_key[1] != (1,))
            if got:
                latest, url, title, summary = got
                base["latest"] = latest
                base["title"] = title
                base["summary"] = summary
                cur, new = version_key(VERSION_LABEL), version_key(latest)
                base["available"] = bool(cur is not None and new is not None and new > cur)
                base["notes"] = url if _NOTES.fullmatch(url) else ""
            if base["available"]:
                if _is_checkout():
                    base["command"] = COMMAND
                else:
                    base["message"] = f"Download the new version from {RELEASES_PAGE}"
            ttl = OK_TTL
        except Exception as e:  # noqa: BLE001 - the page's answer, never an exception
            kind, detail = _failure(e)
            base.update(available=False, error=detail, error_kind=kind)
            ttl = FAIL_TTL
        _CACHE[:] = [now, ttl, base]
        return _wait(base, now)


# Forgets the remembered answer and the forced-check clock (tests).
def reset() -> None:
    with _LOCK:
        _CACHE.clear()
        _LAST_FORCE[0] = 0.0
