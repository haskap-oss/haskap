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
import threading
import time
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


# Returns: The release list's newest published release as (version without the v, html_url),
#   drafts and tags that are not versions ignored, and pre-releases unless ``prereleases`` (a
#   stable Haskap is offered stable releases only, as the desktop app's updater does); None when
#   there is none.
def latest_release(releases, prereleases: bool = True) -> tuple[str, str] | None:
    best = None
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        tag = str(r.get("tag_name") or "")
        key = version_key(tag)
        if key is not None and not prereleases and (r.get("prerelease") or key[1] != (1,)):
            continue
        if key is not None and (best is None or key > best[0]):
            best = (key, tag.lstrip("v"), str(r.get("html_url") or ""))
    return (best[1], best[2]) if best else None


# Returns: Whether the checkout root holds a .git directory (a worktree's file counts too).
def _is_checkout() -> bool:
    return (ROOT / ".git").exists()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# Returns: The releases list from GitHub (a list of objects).
# Errors: OSError/ValueError/TypeError (network, a bad status, a bad body).
def _fetch() -> list:
    req = urllib.request.Request(RELEASES_URL, headers={
        "User-Agent": "Haskap-update-check", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        body = json.loads(resp.read(MAX_BYTES).decode("utf-8"))
    if not isinstance(body, list):  # e.g. {"message": "API rate limit exceeded"}
        raise TypeError("GitHub's answer is not a release list")
    return body


# Returns: {enabled, current, latest, available, notes, command, message, checked_at}, or
#   {enabled: False}; {available: False, error} when GitHub could not be asked. Never raises.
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
            return _CACHE[2]
        base = {"enabled": True, "current": VERSION_LABEL, "latest": "", "available": False,
                "notes": "", "command": "", "message": "", "checked_at": _now()}
        try:
            cur_key = version_key(VERSION_LABEL)
            got = latest_release(_fetch(), prereleases=cur_key is None or cur_key[1] != (1,))
            if got:
                latest, url = got
                base["latest"] = latest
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
            base.update(available=False, error=f"{type(e).__name__}: {e}"[:200])
            ttl = FAIL_TTL
        _CACHE[:] = [now, ttl, base]
        return base


# Forgets the remembered answer and the forced-check clock (tests).
def reset() -> None:
    with _LOCK:
        _CACHE.clear()
        _LAST_FORCE[0] = 0.0
