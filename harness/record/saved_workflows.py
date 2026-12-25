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

import json
import re
import secrets
import time
from pathlib import Path

SCHEMA = 1
DIR_NAME = "saved-workflows"
IMPORTED_DIR = "imported-workflows"
TRASH_DIR = "workflow-trash"
LOCK_NAME = "saved-workflows.lock"
ID_RE = re.compile(r"ws-[0-9a-f]{10}")
IMPORTED_RE = re.compile(r"wi-[0-9a-f]{10}")
NAME_MIN, NAME_MAX = 2, 60
DESCRIPTION_MAX = 300
MAX_INPUTS = 8
INPUT_NAME_MAX = 40
HINT_MAX = 160
DEFAULT_MAX = 200
# A saved workflow's checks and what it delivers: as many lines, as long, as a plan's "done when"
# may have (harness.haskap_agents.planner.propose_task checks it), so any plan can be saved.
MAX_LINES = 12
LINE_MAX = 400
# How a saved workflow runs when it is used: "steps" (its steps in order, then Haskap's checks,
# then the person's decision: the workflow every plan gets, harness.haskap_agents.planner.
# plan_to_workflow) or "own" (its own workflow document, as Haskap's own workflow for a plan is).
SHAPES = ("steps", "own")
# A workflow's node fields that a run sets (harness.host.modifiers: the model and the machine of
# a step, tests that must pass, the reviewers' models), that hold a project's own memory (notes),
# or that name the person's Library items for one run (library). A saved or exported workflow
# never holds them: they are left out, and said.
RUN_ONLY = {"model": "its model", "machine": "its machine", "notes": "its project notes",
            "reviewers": "its reviewers' models", "tests": "its test command",
            "fail_to_pass": "the tests that must pass", "library": "its Library items"}


class SavedWorkflowError(ValueError):
    # Stores the problems; the message joins them.
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems) or "refused")


# Returns: (workflow ``doc`` without RUN_ONLY's fields, what was left out in words).
def strip_run_only(doc: dict) -> tuple[dict, list[str]]:
    out = {**doc, "nodes": []}
    said = []
    for n in doc.get("nodes") or []:
        if not isinstance(n, dict):
            out["nodes"].append(n)
            continue
        gone = [k for k in RUN_ONLY if n.get(k) not in (None, "", [])]
        if gone:
            said.append(f"{n.get('label') or n.get('id')}: "
                        + ", ".join(RUN_ONLY[k] for k in gone))
        kept = {k: v for k, v in n.items() if k not in RUN_ONLY}
        if isinstance(n.get("race"), dict):
            # (The step stays one two agents try; the second one's model is picked when it runs.)
            its = [k for k in ("model", "machine") if n["race"].get(k)]
            if its:
                said.append(f"{n.get('label') or n.get('id')}: its second agent's " + " and ".join(its))
            kept["race"] = {k: v for k, v in n["race"].items() if k not in RUN_ONLY}
        out["nodes"].append(kept)
    return out, said


# Returns: ``v`` as one line of text (whitespace runs made one space).
def _line(v) -> str:
    return " ".join(str(v or "").split())


# Returns: (the inputs ``raw`` names, checked: [{"name", "hint", "default"}], the problems). An
#   input is a name of 1 to INPUT_NAME_MAX characters (no two the same, whatever their case), a
#   short hint (at most HINT_MAX) and an optional default (at most DEFAULT_MAX).
def check_inputs(raw) -> tuple[list[dict], list[str]]:
    if raw in (None, ""):
        return [], []
    if not isinstance(raw, list):
        return [], ["inputs is a list of {name, hint, default}"]
    out, problems, seen = [], [], set()
    for k, x in enumerate(raw, 1):
        if not isinstance(x, dict):
            problems.append(f"input {k} is not an object")
            continue
        name, hint, default = _line(x.get("name")), _line(x.get("hint")), _line(x.get("default"))
        if not name or len(name) > INPUT_NAME_MAX:
            problems.append(f"input {k} needs a name of 1 to {INPUT_NAME_MAX} characters")
            continue
        if name.lower() in seen:
            problems.append(f"input {k}: {name!r} is named twice")
            continue
        if len(hint) > HINT_MAX:
            problems.append(f"input {k} ({name}): the hint is at most {HINT_MAX} characters")
            continue
        if len(default) > DEFAULT_MAX:
            problems.append(f"input {k} ({name}): the default is at most {DEFAULT_MAX} "
                            "characters")
            continue
        seen.add(name.lower())
        out.append({"name": name, "hint": hint, "default": default})
    if len(out) > MAX_INPUTS:
        problems.append(f"a workflow asks for at most {MAX_INPUTS} inputs")
    return out, problems


# Returns: The problems with a saved workflow's ``name`` and ``description`` (one line each).
def check_meta(name, description) -> list[str]:
    problems = []
    name, description = str(name or ""), str(description or "")
    if not NAME_MIN <= len(_line(name)) <= NAME_MAX or "\n" in name.strip():
        problems.append(f"the name is one line of {NAME_MIN} to {NAME_MAX} characters")
    if len(_line(description)) > DESCRIPTION_MAX or "\n" in description.strip():
        problems.append(f"the description is one line of at most {DESCRIPTION_MAX} characters")
    return problems


# Returns: (``raw`` as at most MAX_LINES short lines of text, the problems): a saved workflow's
#   checks or what it delivers, in words. ``what`` names them in a problem.
def check_lines(raw, what: str) -> tuple[list[str], list[str]]:
    if raw in (None, ""):
        return [], []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        return [], [f"{what} is a list of short sentences"]
    out = [_line(x) for x in raw if _line(x)]
    if len(out) > MAX_LINES or any(len(x) > LINE_MAX for x in out):
        return [], [f"{what}: at most {MAX_LINES} lines of at most {LINE_MAX} characters"]
    return out, []


# Returns: ``lines`` made to fit check_lines: the first MAX_LINES, each longer than LINE_MAX cut at
#   a word with "…" (for a plan proposed before its "done when" was held to them).
def fit_lines(lines) -> list[str]:
    out = []
    for x in [_line(str(x)) for x in lines or [] if _line(str(x))][:MAX_LINES]:
        if len(x) > LINE_MAX:
            x = x[:LINE_MAX - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"
        out.append(x)
    return out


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


# Returns: The workflow record, or None if unreadable. A damaged date sorts like
#   a missing one so the rest of the list and its export remain available.
def _read(p: Path) -> dict | None:
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("workflow"), dict):
        return None
    from harness.entries import registry
    from harness.runtime import private_json

    for field in ("saved_at", "imported_at", "trashed_at"):
        if field in rec:
            rec[field] = private_json.number(rec[field])
    try:
        # One saved when an entry went by an id since replaced uses its replacement.
        return {**rec, "workflow": registry.renamed_workflow(rec["workflow"]),
                **({"steps": registry.renamed(rec["steps"])} if "steps" in rec else {})}
    except ValueError:
        return rec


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
        doc, _said = checked_for_saving({**(workflow or {}), "name": _line(name),
                                         "description": _line(description)})
    except SavedWorkflowError as exc:
        problems += exc.problems
    if problems:
        raise SavedWorkflowError(problems)
    rec = {"schema": SCHEMA, "id": "ws-" + secrets.token_hex(5), "name": _line(name),
           "description": _line(description), "workflow": doc, "shape": shape,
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
    d = _dir()
    out = [r for r in (_read(p) for p in (sorted(d.glob("ws-*.json")) if d.is_dir() else []))
           if r is not None and ID_RE.fullmatch(str(r.get("id") or ""))]
    return sorted(out, key=lambda r: r.get("saved_at", 0), reverse=True)


# Returns: Every imported workflow record ({"id", "workflow", "imported_at", "inputs"?}), oldest
#   first; a file that cannot be read is left out.
def imported() -> list[dict]:
    d = _imported_dir()
    out = [r for r in (_read(p) for p in (sorted(d.glob("wi-*.json")) if d.is_dir() else []))
           if r is not None]
    return sorted(out, key=lambda r: r.get("imported_at") or 0)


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
    wid = str(wid or "")
    if ID_RE.fullmatch(wid):
        return _read(_dir() / f"{wid}.json")
    if IMPORTED_RE.fullmatch(wid):
        return _read(_imported_dir() / f"{wid}.json")
    return None


# Returns: Every workflow the Workflows tab lists, as one shape: {"id", "name", "description",
#   "workflow", "steps", "shape", "inputs", "checks", "delivers", "source", "used", "kind":
#   "saved" | "imported"}: the saved ones newest first, then the imported ones oldest first.
def every() -> list[dict]:
    out = [{**r, "kind": "saved", "used": len(r.get("used_in") or [])} for r in listing()]
    for r in imported():
        doc = r["workflow"]
        out.append({"id": str(r.get("id")), "name": str(doc.get("name") or "A workflow"),
                    "description": str(doc.get("description") or ""), "workflow": doc,
                    "steps": [], "shape": "own", "inputs": list(r.get("inputs") or []),
                    "checks": [], "delivers": [], "source": {"from": "import"},
                    "used": len(r.get("used_in") or []), "used_in": list(r.get("used_in") or []),
                    "kind": "imported"})
    return out


# Returns: The workflow (as ``every`` gives it) that ``key`` names: its id, else its name (case
#   and spacing ignored); None when none does.
def find(key: str) -> dict | None:
    key = str(key or "").strip()
    rows = every()
    hit = next((r for r in rows if r["id"] == key), None)
    if hit is None:
        want = _line(key).lower()
        hit = next((r for r in rows if _line(r["name"]).lower() == want), None)
    return hit


# Returns: Whether workflow record ``r`` (every's shape) has the person's saved agent ``aid`` do
#   a step: one of its steps names it (or as the second agent that tries it), or an agent node of its
#   workflow does.
def uses_agent(r: dict, aid: str) -> bool:
    aid = str(aid or "")
    if not aid:
        return False
    nodes = [n for n in (r.get("workflow") or {}).get("nodes") or [] if isinstance(n, dict)]
    mine = [s for s in r.get("steps") or [] if isinstance(s, dict)]
    seconds = [x["race"].get("saved_agent") for x in [*mine, *nodes] if isinstance(x.get("race"), dict)]
    steps = [*(s.get("saved_agent") for s in mine), *seconds]
    nodes = [n.get("saved_agent") for n in nodes if n.get("type") == "agent"]
    return any(isinstance(x, dict) and x.get("id") == aid for x in steps + nodes)


# Returns: The names of the saved and imported workflows that have the person's saved agent
#   ``aid`` do a step (uses_agent), in every's order.
def users_of(aid: str) -> list[str]:
    return [r["name"] for r in every() if uses_agent(r, aid)]


# Records that conversation ``cid`` used workflow ``wid`` for a plan (each conversation once), or that
#   run ``cid`` of one of its schedules (harness.ui.workflow_schedules) did; a workflow that is no longer
#   kept is left alone.
def mark_used(wid: str, cid: str) -> None:
    from harness.runtime import private_json

    wid = str(wid or "")
    path = (_dir() if ID_RE.fullmatch(wid) else _imported_dir()
            if IMPORTED_RE.fullmatch(wid) else None)
    if path is None:
        return
    with private_json.locked(LOCK_NAME):
        rec = _read(path / f"{wid}.json")
        if rec is None or cid in (rec.get("used_in") or []):
            return
        rec["used_in"] = [*(rec.get("used_in") or []), str(cid)][-200:]
        _write(path / f"{wid}.json", rec)


# ---------------------------------------------------------------- Rename, Delete and Trash
# A workflow is renamed and deleted as an agent of the person's is (harness.catalog.agent_trash):
# Delete moves its file to <config dir>/workflow-trash/<id>.json (the same file, with when it was
# deleted), so nothing lists or uses it there; Restore moves it back; Delete permanently removes
# it. A plan made from it is left alone: its conversation's record keeps its own copy.

# Returns: The folder a saved or imported workflow ``wid`` is kept in, or None for no such id.
def _home(wid: str) -> Path | None:
    wid = str(wid or "")
    return _dir() if ID_RE.fullmatch(wid) else _imported_dir() \
        if IMPORTED_RE.fullmatch(wid) else None


# Returns: The folder a deleted workflow waits in (not created).
def trash_dir() -> Path:
    from harness.runtime import private_json

    return private_json.config_dir() / TRASH_DIR


# Returns: Record ``rec``'s name: a saved workflow's own, an imported one's document's.
def _name_of(rec: dict) -> str:
    return _line(rec.get("name") or (rec.get("workflow") or {}).get("name") or "A workflow")


# Returns: Trash's item for deleted record ``rec``: {"id", "kind": "saved" | "imported", "name",
#   "trashed_at"}.
def _item(rec: dict) -> dict:
    wid = str(rec.get("id") or "")
    return {"id": wid, "kind": "saved" if ID_RE.fullmatch(wid) else "imported",
            "name": _name_of(rec), "trashed_at": rec.get("trashed_at")}


# Returns: The id of the workflow listed (every) whose name is ``name`` (case and spacing
#   ignored), other than ``wid``; "" when none is.
def _named(name: str, wid: str = "") -> str:
    want = _line(name).lower()
    return next((r["id"] for r in every() if r["id"] != wid and _line(r["name"]).lower() == want),
                "")


# Renames workflow ``wid`` (saved or imported) to ``name``, checked as a new one's is
#   (check_meta), and never a name another listed workflow has. Only its name changes (on its
#   document too); a plan made from it keeps the name it had.
# Returns: The record.  Errors: SavedWorkflowError in plain words; nothing is written then.
def rename(wid: str, name: str) -> dict:
    from harness.runtime import private_json

    problems = check_meta(name, "")
    if problems:
        raise SavedWorkflowError(problems)
    name = _line(name)
    home = _home(wid)
    with private_json.locked(LOCK_NAME):
        rec = _read(home / f"{wid}.json") if home else None
        if rec is None:
            raise SavedWorkflowError(["there is no such workflow"])
        if _named(name, wid):
            raise SavedWorkflowError([f"another workflow is named {name}: choose another name"])
        rec["workflow"] = {**rec["workflow"], "name": name}
        if ID_RE.fullmatch(wid):
            rec["name"] = name
        _write(home / f"{wid}.json", rec)
    return rec


# Moves workflow ``wid`` (saved or imported) to Trash.  Returns: its Trash item (_item).
# Errors: SavedWorkflowError when there is no such workflow.
def trash(wid: str) -> dict:
    from harness.runtime import private_json

    home = _home(wid)
    with private_json.locked(LOCK_NAME):
        rec = _read(home / f"{wid}.json") if home else None
        if rec is None:
            raise SavedWorkflowError(["there is no such workflow"])
        rec["trashed_at"] = time.time()
        _write(trash_dir() / f"{wid}.json", rec)
        (home / f"{wid}.json").unlink(missing_ok=True)
    return _item(rec)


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
        if _named(_name_of(rec)):
            raise SavedWorkflowError([(f"another workflow is named {_name_of(rec)} now: rename "
                                       "that one first, then restore this one")])
        item = _item(rec)
        rec.pop("trashed_at", None)
        _write(home / f"{wid}.json", rec)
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
    return _item(rec)


# Returns: Trash's workflows, newest first (_item each); a file that cannot be read is left out.
def trashed() -> list[dict]:
    d = trash_dir()
    rows = [_item(r) for r in (_read(p) for p in (sorted(d.glob("w[si]-*.json"))
                                                  if d.is_dir() else []))
            if r is not None and _home(str(r.get("id") or ""))]
    return sorted(rows, key=lambda r: r["trashed_at"] or 0, reverse=True)


# Returns: The Trash item of the deleted workflow ``key`` names (its id, else its name, case and
#   spacing ignored), or None when none in Trash does.
def in_trash(key: str) -> dict | None:
    key = str(key or "").strip()
    rows = trashed()
    want = _line(key).lower()
    return next((r for r in rows if r["id"] == key), None) \
        or next((r for r in rows if _line(r["name"]).lower() == want), None)
