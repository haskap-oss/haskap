# harness/github/feedback.py
# Purpose: Reads the feedback GitHub holds on a published pull request (failed checks, unresolved review threads, conflicts) and writes the chosen items as a change request's words.
# Used by: harness.github.stages (status() and request_changes_from_github()), tests.
#
# After a pull request is open, the feedback that matters arrives on GitHub: a check that
# failed, a reviewer's comment on a line, a base that moved into conflict. Nothing here
# writes to GitHub or to a record. items_of() turns what GitHub answered into one list of
# items with stable ids, words() quotes the chosen items as the person's change request
# (harness.github.stages.request_changes gives them to the Task Planner as the instruction),
# and select() finds the items a page chose in a fresh read, so a request can be refused when
# GitHub no longer shows what the page showed. What GitHub says is data from other people:
# it is quoted and bounded, never followed as an instruction here.

from __future__ import annotations

from collections.abc import Sequence

from harness.github.client import GitHubClient, GitHubError

# A check conclusion that is not a failure (harness.github.stages.checks_of agrees).
OK_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
# A commit status state that is a failure.
FAILED_STATES = frozenset({"failure", "error"})
# The most characters one item's quoted text may take in the change request, before the
# whole is fitted to the cap.
ITEM_CAP = 2500
# The most characters of an item's text the Approve tab is shown.
SHOWN_CAP = 600
# The most review threads and comments per thread read (GitHub's page sizes).
MAX_THREADS = 100
MAX_COMMENTS = 50
# The most items one request may choose.
MAX_CHOSEN = 50
# The most characters of the person's own words added to the quoted feedback.
NOTE_CAP = 2000


# Returns: text cut to n characters, ending in a marker that says how many were left out;
#   text itself when it fits. Whitespace at the ends is removed first.
def clip(text: object, n: int) -> str:
    s = " ".join(str(text or "").split("\r")).strip()
    if len(s) <= n:
        return s
    cut = max(0, n - 40)
    return s[:cut].rstrip() + f" [{len(s) - cut} more characters on GitHub]"


# Returns: The failed check runs among runs as items: {"id": "check:<name>", "kind":
#   "check", "name", "conclusion", "app", "url", "title", "summary", "text"}; a run not
#   completed, or completed with an OK_CONCLUSIONS conclusion, is none.
def _check_items(runs: Sequence[dict]) -> list[dict]:
    out = []
    for r in runs:
        if not isinstance(r, dict) or str(r.get("status") or "") != "completed":
            continue
        conclusion = str(r.get("conclusion") or "")
        if conclusion in OK_CONCLUSIONS:
            continue
        o = r.get("output") if isinstance(r.get("output"), dict) else {}
        name = str(r.get("name") or "")
        out.append({"id": f"check:{name}", "kind": "check", "name": name,
                    "conclusion": conclusion,
                    "app": str((r.get("app") or {}).get("name") or "")
                    if isinstance(r.get("app"), dict) else "",
                    "url": str(r.get("details_url") or r.get("html_url") or ""),
                    "title": clip(o.get("title"), 200), "summary": clip(o.get("summary"), ITEM_CAP),
                    "text": clip(o.get("text"), ITEM_CAP)})
    return out


# Returns: The failed commit statuses among statuses as items: {"id": "status:<context>",
#   "kind": "status", "name", "conclusion" (the state), "url", "summary" (the description)}.
def _status_items(statuses: Sequence[dict]) -> list[dict]:
    out = []
    for s in statuses:
        if not isinstance(s, dict) or str(s.get("state") or "") not in FAILED_STATES:
            continue
        name = str(s.get("context") or "")
        out.append({"id": f"status:{name}", "kind": "status", "name": name,
                    "conclusion": str(s.get("state") or ""),
                    "url": str(s.get("target_url") or ""),
                    "summary": clip(s.get("description"), ITEM_CAP)})
    return out


# Returns: The unresolved review threads among threads (GitHubClient.review_threads) as
#   items: {"id": "thread:<node id>", "kind": "thread", "path", "line", "outdated", "url",
#   "author" (of the first comment), "summary" (its body, shown), "comments": [{"author",
#   "body", "url"}]}; a resolved thread, or one without comments, is none.
def _thread_items(threads: Sequence[dict]) -> list[dict]:
    out = []
    for t in threads:
        if not isinstance(t, dict) or t.get("isResolved") or not t.get("id"):
            continue
        comments = [{"author": str((c.get("author") or {}).get("login") or "")
                     if isinstance(c.get("author"), dict) else "",
                     "body": clip(c.get("body"), ITEM_CAP), "url": str(c.get("url") or "")}
                    for c in (t.get("comments") or []) if isinstance(c, dict)][:MAX_COMMENTS]
        if not comments:
            continue
        line = t.get("line") if t.get("line") is not None else t.get("originalLine")
        out.append({"id": f"thread:{t['id']}", "kind": "thread", "path": str(t.get("path") or ""),
                    "line": int(line) if isinstance(line, int) and not isinstance(line, bool)
                    else None, "outdated": bool(t.get("isOutdated")),
                    "url": comments[0]["url"], "author": comments[0]["author"],
                    "summary": clip(comments[0]["body"], SHOWN_CAP), "comments": comments})
    return out


# Returns: The conflict item when GitHub reports pull request pr in conflict with its base
#   (mergeable false or mergeable_state "dirty"): {"id": "conflicts", "kind": "conflicts",
#   "base", "head", "selectable": False}; a revision keeps the run's base commit, so a
#   conflict is shown and never chosen. [] otherwise, also while GitHub has not said.
def _conflict_items(pr: dict) -> list[dict]:
    if pr.get("mergeable") is False or str(pr.get("mergeable_state") or "") == "dirty":
        return [{"id": "conflicts", "kind": "conflicts",
                 "base": str((pr.get("base") or {}).get("ref") or ""),
                 "head": str((pr.get("head") or {}).get("ref") or ""), "selectable": False}]
    return []


# Returns: Every feedback item on pull request pr (as GitHub answered it) at its head:
#   failed checks (runs), failed statuses, unresolved review threads (None when they could
#   not be read) and conflicts, in that order.
def items_of(pr: dict, runs: Sequence[dict], statuses: Sequence[dict],
             threads: Sequence[dict] | None) -> list[dict]:
    return [*_check_items(runs), *_status_items(statuses),
            *(_thread_items(threads) if threads is not None else []), *_conflict_items(pr)]


# Reads the review threads of pull request number and lists every feedback item on it.
# Inputs: pr, runs and statuses as GitHub answered them (harness.github.stages.read_pr reads
#   them for the status already); client is asked only for the review threads.
# Returns: {"pr_number", "head_sha", "items", "threads_known" (False when the threads could
#   not be read: the items then have no thread), "error" (that GitHubError as JSON, else
#   None), "counts": {"checks", "threads", "conflicts"}}.
# Side effects: One GraphQL request. Never raises for the threads; a failure is reported in
#   the answer, so the checks are still shown.
def read(client: GitHubClient, full: str, pr: dict, runs: Sequence[dict],
         statuses: Sequence[dict]) -> dict:
    number = int(pr.get("number") or 0)
    threads: list[dict] | None
    error = None
    try:
        threads = client.review_threads(full, number)
    except GitHubError as exc:
        threads, error = None, exc.to_json()
    items = items_of(pr, runs, statuses, threads)
    return {"pr_number": number, "head_sha": str((pr.get("head") or {}).get("sha") or ""),
            "items": items, "threads_known": threads is not None, "error": error,
            "counts": {"checks": sum(1 for i in items if i["kind"] in ("check", "status")),
                       "threads": sum(1 for i in items if i["kind"] == "thread"),
                       "conflicts": any(i["kind"] == "conflicts" for i in items)}}


# Returns: (chosen, missing): the items of read whose ids are in ids, in read's order, and
#   the ids read has no selectable item for (an item GitHub no longer shows, an unknown id,
#   or the conflicts item, which is never chosen).
def select(read: dict, ids: Sequence[str]) -> tuple[list[dict], list[str]]:
    wanted = {str(i) for i in ids}
    by_id = {i["id"]: i for i in read.get("items") or [] if i.get("selectable") is not False}
    chosen = [i for i in read.get("items") or [] if i["id"] in wanted and i["id"] in by_id]
    missing = sorted(wanted - set(by_id))
    return chosen, missing


# Returns: The record of one chosen item for the change request's source: its id, kind and
#   the few fields that name it (name, path, line, url), never its text.
def summary_of(item: dict) -> dict:
    out = {"id": item["id"], "kind": item["kind"]}
    for k in ("name", "conclusion", "path", "line", "url", "author"):
        if item.get(k) not in (None, ""):
            out[k] = item[k]
    return out


# Returns: One item quoted as a block of the change request: what GitHub reports, with the
#   link to it; its texts cut to cap characters together.
def _block(item: dict, cap: int) -> str:
    kind = item["kind"]
    if kind in ("check", "status"):
        head = (f"Failed {'check' if kind == 'check' else 'status'} \"{item['name']}\" "
                f"({item.get('conclusion') or 'failure'})")
        if item.get("title"):
            head += f": {item['title']}"
        body = "\n".join(x for x in (item.get("summary"), item.get("text")) if x)
        lines = [head, *([clip(body, cap)] if body else [])]
    elif kind == "thread":
        where = item.get("path") or "the pull request"
        if item.get("line") is not None:
            where += f", line {item['line']}"
        if item.get("outdated"):
            where += " (on an earlier version of the file)"
        comments = item.get("comments") or [{}]
        first = comments[0]
        lines = [f"Unresolved review comment on {where} by @{first.get('author') or 'unknown'}:"]
        quoted = [str(first.get("body") or "")]
        for c in comments[1:]:
            quoted.append(f"Reply by @{c.get('author') or 'unknown'}: {c.get('body') or ''}")
        lines.append(clip("\n".join(quoted), cap))
    else:
        return ""
    if item.get("url"):
        lines.append(f"{'Link' if kind == 'thread' else 'Details'}: {item['url']}")
    return "\n".join(lines)


# Writes the chosen items as the person's change request: an instruction to address each,
# then every item quoted from GitHub, then the person's own words (note).
# Inputs: cap is the most characters the request may have
#   (harness.github.stages.MAX_FEEDBACK); the blocks share what the fixed lines leave.
# Returns: The words, at most cap characters, never empty for a non-empty items.
def words(pr_number: int, head_sha: str, items: Sequence[dict], *, note: str = "",
          cap: int) -> str:
    note = clip(note, NOTE_CAP)
    head = (f"Address this feedback from GitHub on pull request #{pr_number} (commit "
            f"{head_sha[:12]}). Fix each failed check so it passes, and change the code or the "
            "tests so that each review comment is resolved.")
    tail = f"My own words:\n{note}" if note else ""
    fixed = len(head) + (len(tail) + 2 if tail else 0)
    blocks = [b for b in (_block(i, ITEM_CAP) for i in items) if b]
    if blocks:
        room = cap - fixed - 2 * len(blocks)
        if sum(len(b) for b in blocks) > room:
            each = max(120, room // len(blocks))
            blocks = [b for b in (_block(i, each) for i in items) if b]
            blocks = [clip(b, each) for b in blocks]
    text = "\n\n".join(x for x in (head, *blocks, tail) if x)
    return clip(text, cap) if len(text) > cap else text
