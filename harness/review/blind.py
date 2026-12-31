# harness/review/blind.py
# Purpose: Blind review topology: assigns reviewers and builds what each one is shown.
# Used by: harness.checks.review, harness.host.checks; tests.
#
# Blindness is a property of the graph, not an instruction in a prompt. Four
# mechanisms combine:
#   1. Type narrowing: harness.models.ReviewPacket is frozen with
#      extra="forbid" and has only what a reviewer needs (ticket, diff, test
#      results, withheld paths, changed tests). to_review_packet() is the only
#      sanctioned way to build one, and copies no attribution field.
#   2. Text scrubbing: builder ids, model names and families, the branch and
#      the worktree path are redacted from the patch, ticket and test output,
#      and _assert_packet_clean() refuses a packet in which one survives.
#   3. Parallel execution: the reviewers of one branch run concurrently under
#      asyncio.gather with no shared conversation, workspace or order.
#   4. Write-only accumulation: VerdictCollector refuses reads until every
#      expected reviewer has returned.
# On a revision round every reviewer gets a new conversation, so it never sees
# its own prior verdict.

from __future__ import annotations

import re
from collections.abc import (
    Awaitable,
    Callable,
    Iterable,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path

from harness.checks.gate import denylisted_paths
from harness.config import ModelSpec
from harness.models import (
    Diff,
    EvidenceOutcome,
    ReviewPacket,
    ReviewVerdict,
    Role,
)

# A reviewer is given the packet (its only information), a model, its role, and
# a sanitized snapshot to work in. The snapshot is a *workspace*, not part of
# the packet: it is named by an opaque candidate id and carries no history, so
# it adds execution without adding identity. The candidate id and round that
# follow are for the *stage*: they go onto the span and nowhere near the
# model, which already sees the id in its snapshot's path.
#
# A retry is the same call with `retry_note=` (keyword): why the previous
# answer was not a review.
ReviewerFn = Callable[..., Awaitable[ReviewVerdict]]
# (candidate_id, role, round) -> the snapshot's path.
SnapshotFn = Callable[[str, Role, int], Path]
# (verdict, round) -> (evidence outcome, detail). The outcome is recorded on
# the verdict; it decides nothing about whether the block counts.
VerifyFn = Callable[[ReviewVerdict, int], tuple[EvidenceOutcome, str]]


# One model's try at a reviewer slot, as the stage that makes the call names
# it: its conversation id, and the error the run being resumed recorded for
# this same call (None when it did not fail there).
@dataclass(frozen=True)
class Attempt:
    # The call's conversation id; the same call has the same id in any run.
    conversation_id: str
    # The error the run being resumed recorded when this same call failed
    # there and was substituted, or None.
    recorded_failure: str | None = None


# (packet, role, the model being tried, round) -> what that attempt is.
# Supplied by the stage, which is what knows how a call is identified; absent,
# attempts carry no id and nothing is replayed.
AttemptFn = Callable[[ReviewPacket, Role, ModelSpec, int], Attempt]


# Returns: text with each token replaced by [REDACTED], case-insensitively.
def scrub(text: str, tokens: Iterable[str]) -> str:
    out = text
    for token in tokens:
        out = re.sub(re.escape(token), "[REDACTED]", out, flags=re.IGNORECASE)
    return out


# Returns: A unified diff as (path, section) pairs in order, split at
#   "diff --git" lines; the path is read from the +++ header (--- for a
#   deletion), since the diff --git line is ambiguous for paths with spaces.
#   Sections without a path are dropped.
def split_patch_by_file(patch: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    current: list[str] = []
    # (Git ends a line at a line feed alone. What a file holds after a carriage return or the like must not pass for the
    # start of another file: a reviewer would not be shown it.)
    for line in patch.split("\n"):
        line += "\n"
        if line.startswith("diff --git ") and current:
            out.append((_section_path(current), "".join(current)))
            current = []
        current.append(line)
    if current:
        # (What follows the last line feed: nothing, but for a patch that was cut.)
        out.append((_section_path(current), "".join(current)[:-1]))
    return [(path, body) for path, body in out if path]


# Returns: A diff section's path from +++, else --- (a deletion), without its
#   a/ or b/ prefix; "" when neither names a file.
def _section_path(lines: list[str]) -> str:
    new = old = ""
    for line in lines:
        if line.startswith("+++ ") and not new:
            new = line[4:].strip()
        elif line.startswith("--- ") and not old:
            old = line[4:].strip()
    for candidate in (new, old):
        if candidate and candidate != "/dev/null":
            return candidate[2:] if candidate[:2] in ("a/", "b/") else candidate
    return ""


# Returns: The count of added and removed lines, ignoring ---/+++ headers.
def _changed_lines(patch: str) -> int:
    n = 0
    for line in patch.split("\n"):
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            n += 1
    return n


# Narrows the diff a reviewer is shown. The gate refuses a denylisted path but
# runs after review, so reviewing (for example) a regenerated lockfile would
# cost full reviews for a file that can never ship.
# Returns: (the diff without denylisted files, with patch and line count
#   recomputed; the withheld paths, sorted). The withheld paths go into the
#   packet so a reviewer is never told an edited diff is complete.
def diff_for_review(diff: Diff, denylist: Sequence[str]) -> tuple[Diff, tuple[str, ...]]:
    hits = {path for path, _ in denylisted_paths(diff.files, denylist)}
    if not hits:
        return diff, ()
    patch = "".join(body for path, body in split_patch_by_file(diff.patch)
                    if path not in hits)
    trimmed = diff.model_copy(update={
        "patch": patch,
        "files": tuple(f for f in diff.files if f not in hits),
        "lines_changed": _changed_lines(patch),
    })
    return trimmed, tuple(sorted(hits))


