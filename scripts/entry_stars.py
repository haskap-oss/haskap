# scripts/entry_stars.py
# Purpose: Writes config/entry-stars.json: each catalog entry's star count on the forge its
#   pinned repository is on (GitHub for nearly all), with the day it was read. The Catalog orders
#   each shelf group's cards by it, most first, and setup installs the popular ones by default
#   (harness.entries.stars).
# Used by: a person or a release step, by hand: `python scripts/entry_stars.py` (only entries not
#   read yet or read more than --max-age days ago are read again; --all reads every one again;
#   --ids reads only those). Read by harness.entries.stars.
#
# GitHub's public API is used without a token, so its limits for a client without one apply: 10
# searches a minute and 60 other requests an hour. The repositories are therefore read in
# batches through the search API (one search names several repositories, as many as fit in its
# 256-character query), and only a repository no search found (renamed, say) is read on its own
# (/repos/<owner>/<name>, which follows a rename). When a limit is reached the script waits for
# it to reset (a search's within a minute) or, for the hourly one, stops and keeps what it read:
# run it again later. A repository on Codeberg or GitLab is read from that forge's public API.
# Nothing else is sent: no token, no account. Entries already read recently are kept as they are
# (the cache), and the output is sorted, so a refresh's diff shows only what changed.

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.entries import registry, stars

NOTE = ("Each catalog entry's star count on its repository's forge (GitHub unless it says "
        "otherwise), read from the forge's public API without a token on the day it says. "
        "Written by scripts/entry_stars.py; read by harness.entries.stars (the Catalog's order "
        "within a group, and which entries setup installs by default).")
AGENT = "haskap-entry-stars"
# Why an entry has no stars: its upstream is not a repository on a forge this reads.
NO_FORGE = ("It has no repository to read stars from (its upstream is its maker's terms), so "
            "it is ordered last in its group and is not installed by default.")
# GitHub's search API takes a query of at most 256 characters.
QUERY_MAX = 256


class LimitReached(Exception):
    pass


# Returns: (the JSON body of a GET of ``url``, its response headers).
# Errors: LimitReached when the forge says its rate limit is reached (with the reset time, epoch
#   seconds, as its argument); urllib.error.HTTPError for any other refusal.
def get(url: str) -> tuple[dict, dict]:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8")), dict(r.headers)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429) and exc.headers.get("X-RateLimit-Remaining") == "0":
            raise LimitReached(int(exc.headers.get("X-RateLimit-Reset") or 0)) from exc
        raise


# Returns: (forge, "owner/name") of a repository URL: forge "github", "codeberg" or "gitlab";
#   (None, "") for one on another host.
def where(repo: str) -> tuple[str | None, str]:
    u = urllib.parse.urlparse(repo)
    path = u.path.strip("/").removesuffix(".git")
    host = {"github.com": "github", "codeberg.org": "codeberg", "gitlab.com": "gitlab"}
    return (host.get(u.netloc.lower()), path) if path.count("/") >= 1 else (None, "")


# Returns: The repositories in ``names`` ("owner/name") in batches, each batch's search query
#   ("repo:a/b repo:c/d ... fork:true") at most QUERY_MAX characters.
def batches(names: list[str]) -> list[list[str]]:
    out: list[list[str]] = []
    cur: list[str] = []
    for n in names:
        q = " ".join(f"repo:{x}" for x in [*cur, n]) + " fork:true"
        if cur and len(q) > QUERY_MAX:
            out.append(cur)
            cur = []
        cur.append(n)
    if cur:
        out.append(cur)
    return out


# Returns: {"owner/name" (as asked, lower case): stars} for one batch, by one search.
def search(batch: list[str]) -> dict[str, int]:
    q = " ".join(f"repo:{x}" for x in batch) + " fork:true"
    url = ("https://api.github.com/search/repositories?per_page=100&q="
           + urllib.parse.quote(q, safe=":/"))
    body, _ = get(url)
    return {str(it["full_name"]).lower(): int(it["stargazers_count"])
            for it in body.get("items") or []}


# Returns: The star count of one repository on ``forge``, read on its own.
def one(forge: str, name: str) -> int:
    if forge == "github":
        body, _ = get(f"https://api.github.com/repos/{name}")
        return int(body["stargazers_count"])
    if forge == "codeberg":
        body, _ = get(f"https://codeberg.org/api/v1/repos/{name}")
        return int(body["stars_count"])
    body, _ = get("https://gitlab.com/api/v4/projects/" + urllib.parse.quote(name, safe=""))
    return int(body["star_count"])


# Reads the stars of ``todo`` ({entry id: (forge, "owner/name")}) into ``rows`` as it goes.
# Returns: The entries not read (a limit reached, or a refusal), with why.
def read(todo: dict[str, tuple[str, str]], rows: dict, today: str) -> dict[str, str]:
    left: dict[str, str] = {}
    gh = sorted({n for f, n in todo.values() if f == "github"}, key=str.lower)
    found: dict[str, int] = {}
    for b in batches(gh):
        while True:
            try:
                found.update(search(b))
                break
            except LimitReached as lim:
                wait = max(1, lim.args[0] - int(time.time()) + 1)
                if wait > 120:
                    for i, (f, n) in todo.items():
                        if n in b:
                            left[i] = "GitHub's search limit was reached"
                    break
                print(f"  waiting {wait}s for GitHub's search limit", flush=True)
                time.sleep(wait)
        time.sleep(1)
    for i, (forge, name) in sorted(todo.items()):
        if i in left:
            continue
        n = found.get(name.lower()) if forge == "github" else None
        try:
            if n is None:
                n = one(forge, name)
        except LimitReached:
            left[i] = f"{forge}'s hourly limit for a client without a token was reached"
            continue
        except (urllib.error.URLError, KeyError, ValueError) as exc:
            left[i] = f"{forge} did not give it ({exc})"
            continue
        rows[i] = {"repo": name, "forge": forge, "stars": n, "read": today}
    return left


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Record each catalog entry's star count.")
    ap.add_argument("--all", action="store_true", help="read every entry again")
    ap.add_argument("--ids", nargs="+", default=None, help="read only these entries again")
    ap.add_argument("--max-age", type=int, default=30,
                    help="read again an entry read more than this many days ago (default 30)")
    ap.add_argument("--out", type=Path, default=stars.DATA)
    args = ap.parse_args(argv)
    today = dt.datetime.now(dt.UTC).date()
    before = (stars.data(args.out).get("entries") or {})
    listed = registry.entries()
    rows: dict[str, dict] = {i: r for i, r in before.items() if i in listed}
    todo: dict[str, tuple[str, str]] = {}
    for i, e in listed.items():
        forge, name = where(e.manifest.upstream.repo)
        if forge is None:
            # No repository to read (a vendor-terms entry: its upstream is its maker's terms
            # page): recorded as such, so it is ordered last in its group and never installed
            # by default (harness.entries.stars.count gives None for it).
            rows[i] = {"repo": name, "forge": None, "stars": 0, "read": today.isoformat(),
                       "why": NO_FORGE}
            print(f"{i}: its repository ({e.manifest.upstream.repo}) is on no forge this reads")
            continue
        old = rows.get(i) or {}
        try:
            age = (today - dt.date.fromisoformat(str(old.get("read")))).days
        except ValueError:
            age = None
        stale = (args.all or (args.ids is not None and i in args.ids)
                 or (args.ids is None and (age is None or age > args.max_age))
                 or str(old.get("repo", "")).lower() != name.lower())
        if stale:
            todo[i] = (forge, name)
    print(f"Reading {len(todo)} of {len(listed)} entries' stars "
          f"({len(listed) - len(todo)} kept as read before).", flush=True)
    left = read(todo, rows, today.isoformat()) if todo else {}
    for i, why in sorted(left.items()):
        print(f"  !! {i}: not read: {why}")
    doc = {"format": 1, "note": NOTE,
           "read": max((str(r["read"]) for r in rows.values()), default=today.isoformat()),
           "entries": dict(sorted(rows.items()))}
    args.out.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {args.out}: {len(rows)} of {len(listed)} entries' stars.")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
