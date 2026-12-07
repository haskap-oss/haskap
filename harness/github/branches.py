# harness/github/branches.py
# Purpose: Checks and suggests the feature branch names an approved commit is published to.
# Used by: harness.host.publish, harness.ui.run_finish; tests.
#
# A name must pass `git check-ref-format --branch` (run with the harness's own
# git, harness.runtime.host_git) and the rules GitHub adds: not HEAD, not a
# full ref, not 40 hexadecimal characters (GitHub refuses those as branch
# names), at most MAX_BYTES bytes, and not in the namespace of the harness's
# internal candidate branches (harness/...). The suggestion is
# haskap/<topic>-<first 6 characters of the run id>: the topic is the changed
# source file's name when the change has one or two, else a few words of the
# commit subject or the task title; it is made collision-free against the
# names the caller says are taken.

from __future__ import annotations

import re

from harness.runtime import host_git

# GitHub stores a branch as refs/heads/<name>, and a ref of at most 255 bytes.
MAX_BYTES = 255 - len("refs/heads/")
PREFIX = "haskap/"
# The harness's internal candidate branches (git_ops.opaque_branch_name):
# never a place an approved commit is published to.
INTERNAL = "harness/"


# Returns: "" when name may be used as a GitHub branch, else the sentence
#   saying why not.
def problem(name: str) -> str:
    if not name or not name.strip():
        return "a branch needs a name"
    if name != name.strip():
        return "a branch name cannot start or end with a space"
    if len(name.encode()) > MAX_BYTES:
        return f"a branch name can be at most {MAX_BYTES} bytes"
    if name == "HEAD" or name.startswith(("refs/", "-")):
        return f"{name!r} is not a branch name GitHub accepts"
    if re.fullmatch(r"[0-9a-fA-F]{40}", name):
        return "GitHub does not accept a branch name that looks like a commit id"
    if name.startswith(INTERNAL):
        return f"{INTERNAL}... is where Haskap keeps its internal candidates; choose another name"
    out = host_git.run("/", "check-ref-format", "--branch", name, timeout=30)
    if out.returncode != 0 or out.stdout.strip() != name:
        return (f"{name!r} is not a valid branch name (git check-ref-format --branch refuses "
                "it: no spaces, '..', '~', '^', ':', '?', '*', '[', '\\', or a trailing '.lock')")
    return ""


# Words that say nothing about a change, left out of a topic taken from a subject or title.
FILLER = frozenset({"the", "a", "an", "is", "are", "be", "this", "that", "it", "its",
                    "repository", "repo", "empty", "add", "adds", "added", "new", "small",
                    "self", "contained", "module", "file", "files", "code", "change",
                    "changes", "implement", "implements", "create", "creates", "with", "and",
                    "or", "for", "to", "of", "in", "on", "at", "by", "from", "root", "python",
                    "make", "makes", "support", "test", "tests", "unit", "unittest", "pytest"})
# File names too common to say what a change is about.
GENERIC = frozenset({"main", "app", "index", "utils", "util", "helpers", "common", "core",
                     "lib", "setup", "conftest", "manage", "settings", "config"})
# Changed files that are not the change's own source: docs, configuration, locks, packaging.
_NOT_SOURCE = re.compile(
    r"(^|/)(tests?|docs?|\.github)/|(^|/)(test_[^/]*|[^/]*_test\.py|__init__\.py|__main__\.py|"
    r"[^/]*\.(md|rst|txt|toml|cfg|ini|ya?ml|json|lock|sum|mod|csv|svg|png|jpg|gif)|"
    r"Makefile|Dockerfile|LICENSE[^/]*|\.[^/]*)$", re.IGNORECASE)
TOPIC_WORDS = 3
TOPIC_CHARS = 24


