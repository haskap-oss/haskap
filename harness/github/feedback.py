# harness/github/feedback.py
# Purpose: Reads the feedback GitHub holds on a published pull request (failed checks, unresolved review threads, conflicts) and writes the chosen items as a change request's words.
# Used by: harness.ui.run_finish; tests.
#
# After a pull request is open, the feedback that matters arrives on GitHub: a check that
# failed, a reviewer's comment on a line, a base that moved into conflict. Nothing here
# writes to GitHub or to a record. items_of() turns what GitHub answered into one list of
# items with stable ids, and words() quotes the chosen items as the person's change request
# (harness.ui.run_finish.fix gives them to the round that fixes the pull request as its
# instruction). What GitHub says is data from other people:
# it is quoted and bounded, never followed as an instruction here.

from __future__ import annotations

from collections.abc import Sequence

from harness.github.client import GitHubClient, GitHubError
from harness.platform import native


# Returns: text cut to n characters, ending in a marker that says how many were left out;
#   text itself when it fits. Whitespace at the ends is removed first.
def clip(text: object, n: int) -> str:
    return native.part("github_feedback").clip(text, n)


# Returns: Every feedback item on pull request pr (as GitHub answered it) at its head:
#   failed checks (runs), failed statuses, unresolved review threads (None when they could
#   not be read) and conflicts, in that order. Each has an "id" ("check:<name>",
#   "status:<context>", "thread:<node id>", "conflicts") and a "kind", and:
#   * a check: "name", "conclusion", "app", "url", "title", "summary", "text";
#   * a status: "name", "conclusion" (the state), "url", "summary" (the description);
#   * a thread: "path", "line", "outdated", "url", "author" (of the first comment), "summary"
#     (its body, shown), "comments": [{"author", "body", "url"}];
#   * the conflicts: "base", "head", "selectable" (False: a revision keeps the run's base commit,
#     so a conflict is shown and never chosen); none while GitHub has not said.
def items_of(pr: dict, runs: Sequence[dict], statuses: Sequence[dict],
             threads: Sequence[dict] | None) -> list[dict]:
    return native.part("github_feedback").items_of(pr, list(runs), list(statuses), threads)


# Reads the review threads of pull request number and lists every feedback item on it.
# Inputs: pr, runs and statuses as GitHub answered them (harness.github.publishing.read_pr
#   reads them for the status already); client is asked only for the review threads.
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


# Writes the chosen items as the person's change request: an instruction to address each,
# then every item quoted from GitHub, then the person's own words (note).
# Inputs: cap is the most characters the request may have
#   (harness.ui.run_finish.MAX_FIX_NOTE); the blocks share what the fixed lines leave.
# Returns: The words, at most cap characters, never empty for a non-empty items.
def words(pr_number: int, head_sha: str, items: Sequence[dict], *, note: str = "",
          cap: int) -> str:
    return native.part("github_feedback").words(pr_number, head_sha, list(items), note, cap)
