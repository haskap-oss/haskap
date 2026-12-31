# harness/haskap_agents/licence_memory.py
# Purpose: The licence answers a person asked Haskap to remember for a project ("Yes, and
#   remember for <project>" in the questions panel's licence question): kept by project, then
#   entry, so a later conversation in the same project is not asked again about that entry.
# Used by: harness.haskap_agents.planner (the licence question, licence_problems,
#   licence_blockers, the view's "licence_remembered", forget_licence), tests/haskap_agents.
#
# Kept in <config dir>/licence-answers.json, private (0600), one writer at a time:
#     {"version": 1, "projects": {"<project path>": {"<entry id>":
#         {"answer": "non-commercial" | "allowed", "label": <the option the person chose>,
#          "at": <time>}}}}
# Only a yes answer is kept (what licence_question's yes options mean): the person may do
# commercial and non-commercial work in one project, so "No, it is commercial" is asked each
# conversation. A remembered answer is the person's own statement about the project's work,
# given in the questions panel; Forget (the plan card) removes it. Nothing here sends anything
# anywhere, and a missing or unreadable file reads as nothing remembered.

from __future__ import annotations

import json
import os
import time

from harness.runtime import private_json

NAME = "licence-answers.json"
LOCK = "licence-answers.lock"
# The answers kept: the yes answers of a licence question (plan_asks.rs, ALLOWED).
KEPT = ("non-commercial", "allowed")


# Returns: ``project`` as the store's key (an absolute, normalised path), or "" for none.
def _key(project: str) -> str:
    p = str(project or "").strip()
    return os.path.normpath(os.path.abspath(os.path.expanduser(p))) if p else ""


def _read() -> dict:
    try:
        doc = json.loads((private_json.config_dir() / NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    projects = doc.get("projects") if isinstance(doc, dict) else None
    return projects if isinstance(projects, dict) else {}


def _write(projects: dict) -> None:
    private_json.write_json(private_json.config_dir() / NAME,
                            {"version": 1, "projects": projects})


# Returns: The answer remembered for ``entry`` in ``project`` ({"answer", "label", "at"}), or
#   None when there is none (or the saved one is not a kept answer).
def remembered(project: str, entry: str) -> dict | None:
    key = _key(project)
    if not key or not entry:
        return None
    got = (_read().get(key) or {}).get(str(entry))
    if not isinstance(got, dict) or got.get("answer") not in KEPT:
        return None
    return {"answer": got["answer"], "label": str(got.get("label") or ""),
            "at": private_json.number(got.get("at"))}


# Remembers ``answer`` (one of KEPT) with the option's ``label`` for ``entry`` in ``project``.
# Returns: True when kept; False for no project or entry, or an answer that is not kept.
# Errors: OSError when the file cannot be written.
# Side effects: Holds licence-answers.lock; rewrites the file (0600).
def remember(project: str, entry: str, answer: str, label: str) -> bool:
    key = _key(project)
    if not key or not entry or answer not in KEPT:
        return False
    with private_json.locked(LOCK):
        projects = _read()
        mine = projects.get(key) if isinstance(projects.get(key), dict) else {}
        mine[str(entry)] = {"answer": answer, "label": str(label or "")[:300], "at": time.time()}
        projects[key] = mine
        _write(projects)
    return True


# Forgets the answer remembered for ``entry`` in ``project``.
# Returns: True when there was one.  Errors: OSError when the file cannot be written.
# Side effects: Holds licence-answers.lock; rewrites the file when it changed.
def forget(project: str, entry: str) -> bool:
    key = _key(project)
    if not key or not entry:
        return False
    with private_json.locked(LOCK):
        projects = _read()
        mine = projects.get(key)
        if not isinstance(mine, dict) or str(entry) not in mine:
            return False
        del mine[str(entry)]
        if not mine:
            del projects[key]
        _write(projects)
    return True
