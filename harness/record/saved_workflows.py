# harness/record/saved_workflows.py
# Purpose: The person's saved workflows: reusable recipes kept in the plan workflow's own format
#   (haskap-host/1, harness.host.workflow), each with its name, one-line description, its steps
#   (a plan's steps, as Haskap's planner proposes them), the inputs it asks for each time it is
#   used (a name, a short hint and an optional default), where it was saved from (a
#   conversation's proposed workflow or its plan) and the conversations that used it; the
#   imported workflows' store beside it (Import a workflow on the Workflows tab); and Rename,
#   Delete (to Trash), Restore and Delete permanently of either kind. Every workflow
#   kept here passed Haskap's own check of a plan's workflow (harness.haskap_agents.planner.
#   checked: its shape, its bounds and its catalog names) and holds nothing a run sets (a step's
#   model, machine, tests, reviewers' models, the person's Library items) or a project's notes.
# Used by: harness.haskap_agents.workflow_recipes (propose, save and use a saved workflow),
#   harness.ui.agents_page (the Workflows tab, Export all workflows, Import a workflow, the
#   workflows Trash's Delete permanently of an agent names), harness.ui.saved_workflow_routes
#   (Rename, Delete, Trash), harness.haskap_agents.planner (a plan from a deleted workflow says
#   so), tests/planning/test_saved_workflows.py.
#
# Records: <config dir>/saved-workflows/ws-<10 hex>.json and <config dir>/imported-workflows/
# wi-<10 hex>.json (a deleted one in <config dir>/workflow-trash/ until it is restored or
# deleted permanently), each 0600 and written atomically (harness.runtime.private_json), one writer
# at a time. A file that cannot be read is left out. Nothing here runs a workflow: a saved
# workflow runs only as a plan Haskap proposes from it, through the plan's own Start, approval
# and controls (harness.ui.plan_runs).

from __future__ import annotations

import re
import secrets
import time
from pathlib import Path

from harness.platform import native

# (The files are read, found and checked in Rust: harness/platform/shared/native/src/record/saved_workflows.rs.)
_native = native.part("saved_workflows")

SCHEMA = 1
DIR_NAME = "saved-workflows"
IMPORTED_DIR = "imported-workflows"
TRASH_DIR = "workflow-trash"
LOCK_NAME = "saved-workflows.lock"
ID_RE = re.compile(r"ws-[0-9a-f]{10}")
IMPORTED_RE = re.compile(r"wi-[0-9a-f]{10}")
# How many characters each may have, how many inputs a workflow may ask for, and how many lines, how long, its
# checks and what it delivers may have.
NAME_MIN, NAME_MAX, DESCRIPTION_MAX = _native.NAME_MIN, _native.NAME_MAX, _native.DESCRIPTION_MAX
MAX_INPUTS, INPUT_NAME_MAX = _native.MAX_INPUTS, _native.INPUT_NAME_MAX
HINT_MAX, DEFAULT_MAX = _native.HINT_MAX, _native.DEFAULT_MAX
MAX_LINES, LINE_MAX = _native.MAX_LINES, _native.LINE_MAX
# How a saved workflow runs when it is used: "steps" (its steps in order, then Haskap's checks,
# then the person's decision: the workflow every plan gets, harness.haskap_agents.planner.
# plan_to_workflow) or "own" (its own workflow document, as Haskap's own workflow for a plan is).
SHAPES = ("steps", "own")
# A workflow's node fields that a run sets, that hold a project's own memory (notes) or that name the
# person's Library items for one run, each with its name in words.
RUN_ONLY: dict[str, str] = _native.RUN_ONLY


class SavedWorkflowError(ValueError):
    # Stores the problems; the message joins them.
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems) or "refused")


# Returns: (workflow ``doc`` without RUN_ONLY's fields, what was left out in words).
def strip_run_only(doc: dict) -> tuple[dict, list[str]]:
    return _native.strip_run_only(doc)


# Returns: (the inputs ``raw`` names, checked: [{"name", "hint", "default"}], the problems). An
#   input is a name of 1 to INPUT_NAME_MAX characters (no two the same, whatever their case), a
#   short hint (at most HINT_MAX) and an optional default (at most DEFAULT_MAX).
def check_inputs(raw) -> tuple[list[dict], list[str]]:
    return _native.check_inputs(raw)


# Returns: The problems with a saved workflow's ``name`` and ``description`` (one line each).
def check_meta(name, description) -> list[str]:
    return _native.check_meta(name, description)


# Returns: (``raw`` as at most MAX_LINES short lines of text, the problems): a saved workflow's
#   checks or what it delivers, in words. ``what`` names them in a problem.
def check_lines(raw, what: str) -> tuple[list[str], list[str]]:
    return _native.check_lines(raw, what)


# Returns: ``lines`` made to fit check_lines: the first MAX_LINES, each longer than LINE_MAX cut at
#   a word with "…" (for a plan proposed before its "done when" was held to them).
def fit_lines(lines) -> list[str]:
    return _native.fit_lines(lines)


# Returns: (workflow ``doc`` checked as a plan's workflow is (harness.haskap_agents.planner.
#   checked) and kept without what a run sets, what was left out in words).
# Errors: SavedWorkflowError with the check's problems.
def checked_for_saving(doc) -> tuple[dict, list[str]]:
    from harness.haskap_agents import planner

    if not isinstance(doc, dict):
        raise SavedWorkflowError(["the workflow is not a haskap-host/1 document"])
    clean, said = strip_run_only(doc)
    data, _sha, problems = planner.checked(clean)
    if problems:
        raise SavedWorkflowError(problems)
    # Kept as checked, without the run's fields its check put back as their defaults.
    return strip_run_only(data)[0], said


def _dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / DIR_NAME


def _imported_dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / IMPORTED_DIR


# Returns: Each entry's old id with the id of the one that replaced it: a workflow saved when an entry went by an
#   id since replaced uses its replacement.
def _replaced() -> dict[str, str]:
    from harness.entries import registry

    try:
        return registry._checkout_replaced()
    except ValueError:
        return {}


# Returns: The folders of the saved, the imported and the deleted workflows, and _replaced().
def _store() -> tuple[Path, Path, Path, dict[str, str]]:
    return _dir(), _imported_dir(), trash_dir(), _replaced()


# Returns: The workflow record, or None if unreadable. A damaged date sorts like
#   a missing one so the rest of the list and its export remain available.
def _read(p: Path) -> dict | None:
    return _native.record(p, _replaced())


# Returns: The record as its file holds it, to be written again with one thing changed: what is damaged in it, or was
#   written by a newer Haskap, is not _read's to lose. None if unreadable.
def _kept(p: Path) -> dict | None:
    return _native.as_kept(p)


def _write(path: Path, rec: dict) -> None:
    from harness.runtime import private_json

    private_json.write_json(path, rec)


# Saves a workflow of the person's: ``workflow`` (haskap-host/1, checked again here and kept
#   without what a run sets), named ``name`` with ``description`` (both put on the document
#   too), with its ``steps`` (a plan's steps: [{entry, entry_point, agent, does, uses, check}]),
#   ``shape`` (SHAPES), the ``inputs`` it asks for each time (check_inputs), its ``checks`` and
#   what it ``delivers`` in words, and its ``source`` ({"conversation", "from": "proposal" |
#   "plan", "version"}).
# Returns: The record.  Errors: SavedWorkflowError with every problem; nothing is written then.
def save(workflow: dict, *, name: str, description: str = "", steps: list | None = None,
         shape: str = "steps", inputs=None, checks=None, delivers=None,
         source: dict | None = None) -> dict:
    from harness.runtime import private_json

    problems = check_meta(name, description)
    got_inputs, why = check_inputs(inputs)
    problems += why
    got_checks, why = check_lines(checks, "checks")
    problems += why
    got_delivers, why = check_lines(delivers, "delivers")
    problems += why
    if shape not in SHAPES:
        problems.append(f"shape is one of {', '.join(SHAPES)}")
    doc = {}
    try:
        doc, _said = checked_for_saving({**(workflow or {}), "name": _native.line(name),
                                         "description": _native.line(description)})
    except SavedWorkflowError as exc:
        problems += exc.problems
    if problems:
        raise SavedWorkflowError(problems)
    rec = {"schema": SCHEMA, "id": "ws-" + secrets.token_hex(5), "name": _native.line(name),
           "description": _native.line(description), "workflow": doc, "shape": shape,
           "steps": [dict(s) for s in steps or [] if isinstance(s, dict)],
           "inputs": got_inputs, "checks": got_checks, "delivers": got_delivers,
           "source": {k: (source or {}).get(k) for k in ("conversation", "from", "version")
                      if (source or {}).get(k) not in (None, "")},
           "saved_at": time.time(), "used_in": []}
    with private_json.locked(LOCK_NAME):
        _write(_dir() / f"{rec['id']}.json", rec)
    return rec


# Returns: Every saved workflow record, newest first; a file that cannot be read is left out.
def listing() -> list[dict]:
    return _native.listing(_store())


# Returns: Every imported workflow record ({"id", "workflow", "imported_at", "inputs"?}), oldest
#   first; a file that cannot be read is left out.
def imported() -> list[dict]:
    return _native.imported(_store())


# Keeps an imported workflow ``workflow`` (already checked by the import) with the ``inputs``
#   its file gave it (checked).  Returns: The record.
def add_imported(workflow: dict, inputs=None) -> dict:
    from harness.runtime import private_json

    got, _why = check_inputs(inputs)
    rec = {"id": "wi-" + secrets.token_hex(5), "workflow": workflow, "imported_at": time.time()}
    if got:
        rec["inputs"] = got
    with private_json.locked(LOCK_NAME):
        _write(_imported_dir() / f"{rec['id']}.json", rec)
    return rec


# Returns: Saved workflow ``wid``'s record, or None.
def get(wid: str) -> dict | None:
    home = _home(wid)
    return _read(home / f"{wid}.json") if home else None


# Returns: Every workflow the Workflows tab lists, as one shape: {"id", "name", "description",
#   "workflow", "steps", "shape", "inputs", "checks", "delivers", "source", "used", "kind":
#   "saved" | "imported"}: the saved ones newest first, then the imported ones oldest first.
def every() -> list[dict]:
    return _native.every(_store())


# Returns: The workflow (as ``every`` gives it) that ``key`` names: its id, else its name (case
#   and spacing ignored); None when none does.
def find(key: str) -> dict | None:
    return _native.find(_store(), key)


# Returns: Whether workflow record ``r`` (every's shape) has the person's saved agent ``aid`` do
#   a step: one of its steps names it (or as the second agent that tries it), or an agent node of its
#   workflow does.
def uses_agent(r: dict, aid: str) -> bool:
    return _native.uses_agent(r, aid)


# Returns: The names of the saved and imported workflows that have the person's saved agent
#   ``aid`` do a step (uses_agent), in every's order.
def users_of(aid: str) -> list[str]:
    return _native.users_of(_store(), aid)


# Records that conversation ``cid`` used workflow ``wid`` for a plan (each conversation once), or that
#   run ``cid`` of one of its schedules (harness.ui.workflow_schedules) did; a workflow that is no longer
#   kept is left alone, and so is a list of uses this Haskap cannot read.
def mark_used(wid: str, cid: str) -> None:
    from harness.runtime import private_json

    path = _home(wid)
    if path is None:
        return
    with private_json.locked(LOCK_NAME):
        rec = _kept(path / f"{wid}.json")
        used = [] if rec is None or rec.get("used_in") is None else rec["used_in"]
        if rec is None or not isinstance(used, list) or cid in used:
            return
        rec["used_in"] = [*used, str(cid)][-200:]
        _write(path / f"{wid}.json", rec)


# ---------------------------------------------------------------- Rename, Delete and Trash
# A workflow is renamed and deleted as an agent of the person's is (harness.catalog.agent_trash):
# Delete moves its file to <config dir>/workflow-trash/<id>.json (the same file, with when it was
# deleted), so nothing lists or uses it there; Restore moves it back; Delete permanently removes
# it. A plan made from it is left alone: its conversation's record keeps its own copy.

# Returns: The folder a saved or imported workflow ``wid`` is kept in, or None for no such id.
def _home(wid: str) -> Path | None:
    kind = _native.kind(str(wid or ""))
    return {"saved": _dir, "imported": _imported_dir}[kind]() if kind else None


# Returns: The folder a deleted workflow waits in (not created).
def trash_dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / TRASH_DIR


# Returns: Record ``rec``'s name: a saved workflow's own, an imported one's document's.
def _name_of(rec: dict) -> str:
    return _native.name_of(rec)


# Renames workflow ``wid`` (saved or imported) to ``name``, checked as a new one's is
#   (check_meta), and never a name another listed workflow has. Only its name changes (on its
#   document too); a plan made from it keeps the name it had.
# Returns: The record.  Errors: SavedWorkflowError in plain words; nothing is written then.
def rename(wid: str, name: str) -> dict:
    from harness.runtime import private_json

    problems = check_meta(name, "")
    if problems:
        raise SavedWorkflowError(problems)
    name = _native.line(name)
    home = _home(wid)
    with private_json.locked(LOCK_NAME):
        rec = _read(home / f"{wid}.json") if home else None
        if rec is None:
            raise SavedWorkflowError(["there is no such workflow"])
        if _native.named(_store(), name, wid):
            raise SavedWorkflowError([f"another workflow is named {name}: choose another name"])
        kept = _kept(home / f"{wid}.json")
        if kept is None:
            raise SavedWorkflowError(["there is no such workflow"])
        for one in (rec, kept):
            one["workflow"] = {**one["workflow"], "name": name}
            if ID_RE.fullmatch(wid):
                one["name"] = name
        _write(home / f"{wid}.json", kept)
    return rec


# Moves workflow ``wid`` (saved or imported) to Trash.  Returns: its Trash item (trashed).
# Errors: SavedWorkflowError when there is no such workflow.
def trash(wid: str) -> dict:
    from harness.runtime import private_json

    home = _home(wid)
    with private_json.locked(LOCK_NAME):
        rec = _read(home / f"{wid}.json") if home else None
        if rec is None:
            raise SavedWorkflowError(["there is no such workflow"])
        rec["trashed_at"] = time.time()
        _write(trash_dir() / f"{wid}.json", {**(_kept(home / f"{wid}.json") or rec), "trashed_at": rec["trashed_at"]})
        (home / f"{wid}.json").unlink(missing_ok=True)
    return _native.item(rec)


# Brings workflow ``wid`` back from Trash, as it was.  Returns: its Trash item.
# Errors: SavedWorkflowError when it is not in Trash, or when another workflow took its name
#   meanwhile (renamed first: it is never renamed here).
def restore(wid: str) -> dict:
    from harness.runtime import private_json

    home = _home(wid)
    with private_json.locked(LOCK_NAME):
        rec = _read(trash_dir() / f"{wid}.json") if home else None
        if rec is None:
            raise SavedWorkflowError(["it is not in Trash"])
        name = _name_of(rec)
        if _native.named(_store(), name, ""):
            raise SavedWorkflowError([(f"another workflow is named {name} now: rename "
                                       "that one first, then restore this one")])
        item = _native.item(rec)
        kept = _kept(trash_dir() / f"{wid}.json") or rec
        kept.pop("trashed_at", None)
        _write(home / f"{wid}.json", kept)
        (trash_dir() / f"{wid}.json").unlink(missing_ok=True)
    return item


# Deletes workflow ``wid`` from Trash for good.  Returns: its Trash item.
# Errors: SavedWorkflowError when it is not in Trash.
def purge(wid: str) -> dict:
    from harness.runtime import private_json

    with private_json.locked(LOCK_NAME):
        rec = _read(trash_dir() / f"{wid}.json") if _home(wid) else None
        if rec is None:
            raise SavedWorkflowError(["it is not in Trash"])
        (trash_dir() / f"{wid}.json").unlink(missing_ok=True)
    return _native.item(rec)


# Returns: Trash's workflows, newest first ({"id", "kind": "saved" | "imported", "name", "trashed_at"} each); a
#   file that cannot be read is left out.
def trashed() -> list[dict]:
    return _native.trashed(_store())


# Returns: The Trash item of the deleted workflow ``key`` names (its id, else its name, case and
#   spacing ignored), or None when none in Trash does.
def in_trash(key: str) -> dict | None:
    return _native.in_trash(_store(), key)
