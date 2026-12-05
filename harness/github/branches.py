# harness/github/branches.py
# Purpose: Checks and suggests the feature branch names an approved commit is published to.
# Used by: harness.github.stages.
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
from collections.abc import Collection

from harness.runtime import host_git, text_words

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


# Returns: A short lower-case slug of text: letters and digits joined by "-",
#   at most cap characters, cut at a word; "change" for text with none.
def slug(text: str, cap: int = 40) -> str:
    # (Accents are dropped, so "Café" gives "cafe"; a branch name stays ASCII.)
    words = re.findall(r"[a-z0-9]+", text_words.ascii_folded(text).lower())
    out = ""
    for w in words:
        nxt = f"{out}-{w}" if out else w
        if len(nxt) > cap:
            break
        out = nxt
    return out or (words[0][:cap] if words else "change")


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


# Returns: The topic of a few words: text's words without a Conventional Commits prefix
#   ("feat(x): "), without FILLER, at most TOPIC_WORDS words and TOPIC_CHARS characters,
#   cut at a word; "" when none is left.
def topic_of(text: str) -> str:
    text = re.sub(r"^\s*[a-z]+(\([^)]*\))?!?:\s*", "", (text or "").splitlines()[0]
                  if text else "", flags=re.IGNORECASE)
    words = [w for w in re.findall(r"[a-z0-9]+", text_words.ascii_folded(text).lower())
             if w not in FILLER]
    return slug(" ".join(words[:TOPIC_WORDS]), TOPIC_CHARS) if words else ""


# Returns: The topic from the changed files: the names (without suffix) of the one or two
#   changed source files that are not tests, docs, configuration or packaging, joined by
#   "-", without GENERIC names; "" otherwise.
def files_topic(files) -> str:
    paths = [str(f.get("path") if isinstance(f, dict) else f or "") for f in files or ()]
    source = [p for p in paths if p and not _NOT_SOURCE.search(p)]
    if not 1 <= len(source) <= 2:
        return ""
    stems = [re.sub(r"\..*$", "", p.rsplit("/", 1)[-1]) for p in source]
    stems = [x for x in stems if x.lower() not in GENERIC]
    return slug(" ".join(stems), TOPIC_CHARS) if stems else ""


# Returns: The suggested feature branch for a run: haskap/<topic>-<first 6 characters of the
#   run id without its "run-" prefix>, the topic the first of files_topic(files),
#   topic_of(subject), topic_of(title), "change"; with -2, -3, ... added until it is neither
#   in taken nor refused by problem(); haskap/<whole run id suffix> after 999.
# Inputs: files are the change's files (paths or {"path"} rows); subject is the commit
#   subject or pull request title the person approved or edited, else the drafted one.
def suggest(title: str, run_id: str, taken: Collection[str] = (), *, files=(),
            subject: str = "") -> str:
    suffix = re.sub(r"[^A-Za-z0-9._-]", "-", run_id.removeprefix("run-")) or "run"
    topic = files_topic(files) or topic_of(subject) or topic_of(title) or "change"
    first = f"{PREFIX}{topic}-{suffix[:6]}"
    name, n = first, 1
    while name in taken or problem(name):
        n += 1
        name = f"{first}-{n}"
        if n > 999:
            return f"{PREFIX}{suffix}"
    return name
