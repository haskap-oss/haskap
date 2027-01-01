# harness/entries/browser_approval.py
# Purpose: The person's approval of a real-world action an entry's browser was about to take
#   (a login, a payment or a purchase, held by harness.runtime.browser_relay): what the run
#   is waiting for (pending.json), and the person's answer to it (answer.json), both in the
#   run's folder under browser-approval/. The run stops its entry while it waits
#   (harness.entries.run), whatever the approval mode: only the person's own answer, from the
#   run page or `harness host approve-action`, lets it go on; no approval mode answers it.
# Used by: harness.entries.run (asks and takes the answer), harness.host.cli and
#   harness.ui.host_runs (show it and answer it), tests/entries.

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from harness.runtime import damaged, file_lock

FOLDER = "browser-approval"
PENDING = "pending.json"
ANSWER = "answer.json"
DECISIONS = ("approve", "decline")
WORDS = {"login": "a login", "payment": "a payment", "purchase": "a purchase"}


# Writes ``doc`` as JSON at ``path`` (temporary file, then rename), never through a link:
# the temporary name is one mkstemp makes up and creates itself, so a link planted at a
# name anyone could guess is never written through onto its target.
def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, indent=1))
        file_lock.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# Returns: The JSON object at ``path``, or None when it is missing, a link or unreadable.
def _read(path: Path) -> dict | None:
    if path.is_symlink():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except (ValueError, RecursionError) as why:
        damaged.left_out(why)
        return None
    if not isinstance(doc, dict):
        damaged.left_out(ValueError("no object"))
        return None
    return doc


# Records that the run in ``run_dir`` waits for the person's approval of ``asked`` (the
# relay's browser_approval event: "id", "action", "url", "what", "target"), for entry
# ``entry_id``; an earlier answer is removed.
def ask(run_dir: Path, asked: dict, entry_id: str = "") -> dict:
    doc = {"id": str(asked.get("id") or ""), "action": str(asked.get("action") or ""),
           "url": str(asked.get("url") or "")[:2000], "what": str(asked.get("what") or "")[:300],
           "target": str(asked.get("target") or "")[:2000], "entry_id": entry_id,
           "asked_at": datetime.now(UTC).isoformat(timespec="seconds")}
    folder = Path(run_dir) / FOLDER
    with contextlib.suppress(FileNotFoundError):
        (folder / ANSWER).unlink()
    _write(folder / PENDING, doc)
    return doc


# Returns: What the run in ``run_dir`` waits for the person to approve, or None.
def pending(run_dir: Path) -> dict | None:
    return _read(Path(run_dir) / FOLDER / PENDING)


# Records the person's ``decision`` ("approve" or "decline") on the approval ``aid`` the run
# in ``run_dir`` waits for.
# Returns: The answer recorded.
# Errors: ValueError when nothing is waiting, it is another approval, or the decision is not
#   one of DECISIONS.
def answer(run_dir: Path, aid: str, decision: str, by: str = "owner") -> dict:
    if decision not in DECISIONS:
        raise ValueError(f"the decision is one of {', '.join(DECISIONS)}, not {decision!r}")
    waiting = pending(run_dir)
    if waiting is None:
        raise ValueError("this run is not waiting for an approval of its browser's")
    if aid and str(waiting.get("id")) != str(aid):
        raise ValueError(f"this run waits for approval {waiting.get('id')}, not {aid}")
    doc = {"id": str(waiting.get("id")), "decision": decision, "by": str(by)[:60],
           "at": datetime.now(UTC).isoformat(timespec="seconds")}
    _write(Path(run_dir) / FOLDER / ANSWER, doc)
    return doc


# Returns: The person's answer to approval ``aid`` once given ({"id", "decision", "by"}),
#   taking it and the request away; None while there is none.
def take(run_dir: Path, aid: str) -> dict | None:
    folder = Path(run_dir) / FOLDER
    got = _read(folder / ANSWER)
    if got is None or str(got.get("id")) != str(aid) or got.get("decision") not in DECISIONS:
        return None
    for name in (ANSWER, PENDING):
        with contextlib.suppress(FileNotFoundError):
            (folder / name).unlink()
    return got


# Removes what the run in ``run_dir`` waited for (its entry ended first).
def clear(run_dir: Path) -> None:
    for name in (ANSWER, PENDING):
        with contextlib.suppress(FileNotFoundError):
            (Path(run_dir) / FOLDER / name).unlink()


# Returns: The question for the person, in words ("Approve a login on https://…?").
def question(doc: dict) -> str:
    what = WORDS.get(str(doc.get("action") or ""), "an action")
    where = str(doc.get("url") or "")
    said = str(doc.get("what") or "")
    return (f"The browser is about to make {what} on {where}"
            + (f" ({said})" if said else "") + ". Approve it?")
