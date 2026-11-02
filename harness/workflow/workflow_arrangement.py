# harness/workflow/workflow_arrangement.py
# Purpose: Keeps the personal categories, collapsed states and order of custom workflows in a sidecar.
# Used by: harness.ui.custom_routes for the My workflows arrangement routes and listing.
# Executable custom-workflow records never contain arrangement. This store grants nothing and
# changes no workflow version, history, export or stack. Its document is
# <config>/custom-workflow-categories.json:
#   {"schema": 1, "categories": [{"id": "cwc-...", "name", "collapsed",
#                                 "workflows": ["cw-...", ...]}, ...],
#    "uncategorized": ["cw-...", ...]}
# Uncategorized membership is absence from every category; its list keeps only that group's
# order. Every write is one locked read, change and atomic replace. A damaged sidecar reads as
# empty with a warning and is kept aside before the next successful change.

from __future__ import annotations

import json
import os
import re
import secrets
import time
from collections.abc import Iterable
from pathlib import Path

from harness.runtime import private_json

SCHEMA = 1
STORE_NAME = "custom-workflow-categories.json"
LOCK_NAME = "custom-workflow-categories.lock"
NAME_MAX = 80
CATEGORY_ID_RE = re.compile(r"cwc-[0-9a-f]{10}")
WORKFLOW_ID_RE = re.compile(r"cw-[0-9a-f]{10}")
CATEGORY_PROBLEM = ("Saved workflow categories could not be read. The damaged file will be kept "
                    "aside before the next change.")


class ArrangementError(ValueError):
    pass


class _DamagedStore(ValueError):
    pass


# Returns: The sidecar's path (not created).
def store_path() -> Path:
    return private_json.config_dir() / STORE_NAME


# Returns: An empty arrangement document.
def _blank() -> dict:
    return {"schema": SCHEMA, "categories": [], "uncategorized": [], "uncategorized_collapsed": False}


# Returns: A category id with the required shape.
# Errors: ArrangementError for an invalid input id.
def _category_id(cid: object) -> str:
    if not isinstance(cid, str) or not CATEGORY_ID_RE.fullmatch(cid):
        raise ArrangementError("Choose a valid workflow category.")
    return cid


# Returns: A workflow id with the required shape.
# Errors: ArrangementError for an invalid input id.
def _workflow_id(wid: object) -> str:
    if not isinstance(wid, str) or not WORKFLOW_ID_RE.fullmatch(wid):
        raise ArrangementError("Choose a valid custom workflow.")
    return wid


# Returns: name with leading, trailing and repeated whitespace collapsed.
# Errors: ArrangementError for a non-string, an empty name or one over NAME_MAX characters.
def _name(name: object) -> str:
    if not isinstance(name, str):
        raise ArrangementError("Type a category name.")
    flat = " ".join(name.split())
    if not flat:
        raise ArrangementError("Type a category name.")
    if len(flat) > NAME_MAX:
        raise ArrangementError(f"Use at most {NAME_MAX} characters.")
    return flat


# Returns: The category cid in doc.
# Errors: KeyError when it does not exist.
def _category(doc: dict, cid: str) -> dict:
    for category in doc["categories"]:
        if category["id"] == cid:
            return category
    raise KeyError(cid)


# Checks that no other category has name, case-insensitively.
# Errors: ArrangementError for a duplicate.
def _free_name(doc: dict, name: str, *, except_id: str = "") -> None:
    folded = name.casefold()
    if any(c["id"] != except_id and c["name"].casefold() == folded
           for c in doc["categories"]):
        raise ArrangementError("A category with that name already exists.")


# Returns: ids with valid workflow ids, each at most once.
# Errors: _DamagedStore when ids is not a list or contains an invalid id.
def _workflow_list(ids: object) -> list[str]:
    if not isinstance(ids, list):
        raise _DamagedStore("workflow order is not a list")
    out: list[str] = []
    for wid in ids:
        if not isinstance(wid, str) or not WORKFLOW_ID_RE.fullmatch(wid):
            raise _DamagedStore("invalid workflow id")
        if wid not in out:
            out.append(wid)
    return out


# Reads and normalises the sidecar. A missing file is empty.
# Errors: _DamagedStore for unreadable, non-JSON, wrong-schema or malformed content.
def _load() -> dict:
    path = store_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return _blank()
    except (OSError, ValueError) as exc:
        raise _DamagedStore("sidecar cannot be read") from exc
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA \
            or not isinstance(raw.get("categories"), list):
        raise _DamagedStore("not a schema-1 arrangement")
    doc = _blank()
    names: set[str] = set()
    ids: set[str] = set()
    placed: set[str] = set()
    for raw_category in raw["categories"]:
        if not isinstance(raw_category, dict):
            raise _DamagedStore("category is not an object")
        cid = raw_category.get("id")
        collapsed = raw_category.get("collapsed", False)
        if not isinstance(cid, str) or not CATEGORY_ID_RE.fullmatch(cid) or cid in ids \
                or not isinstance(collapsed, bool):
            raise _DamagedStore("invalid category")
        try:
            name = _name(raw_category.get("name"))
        except ArrangementError as exc:
            raise _DamagedStore("invalid category name") from exc
        folded = name.casefold()
        if folded in names:
            raise _DamagedStore("duplicate category name")
        workflows = [wid for wid in _workflow_list(raw_category.get("workflows", []))
                     if wid not in placed]
        placed.update(workflows)
        ids.add(cid)
        names.add(folded)
        doc["categories"].append({"id": cid, "name": name, "collapsed": collapsed,
                                  "workflows": workflows})
    doc["uncategorized"] = [wid for wid in _workflow_list(raw.get("uncategorized", []))
                            if wid not in placed]
    uncollapsed = raw.get("uncategorized_collapsed", False)
    if not isinstance(uncollapsed, bool):
        raise _DamagedStore("invalid Uncategorized collapsed state")
    doc["uncategorized_collapsed"] = uncollapsed
    return doc


# Moves a damaged sidecar aside before a successful change replaces it.
def _set_aside() -> None:
    path = store_path()
    kept = path.with_name(f"{STORE_NAME}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    os.replace(path, kept)
    os.chmod(kept, 0o600)


# Runs fn under the store lock and writes its changed document atomically.
def _change(fn):
    with private_json.locked(LOCK_NAME):
        damaged = False
        try:
            doc = _load()
        except _DamagedStore:
            doc, damaged = _blank(), True
        out = fn(doc)
        if damaged:
            _set_aside()
        private_json.write_json(store_path(), doc)
        return out


# Removes unknown and duplicate ids and appends new uncategorized ids in workflow_ids order.
def _normalized_view(doc: dict, workflow_ids: Iterable[str]) -> dict:
    order = list(dict.fromkeys(workflow_ids))
    known = set(order)
    placed: set[str] = set()
    categories = []
    for category in doc["categories"]:
        workflows = [wid for wid in category["workflows"] if wid in known and wid not in placed]
        placed.update(workflows)
        categories.append({**category, "workflows": workflows})
    uncategorized = [wid for wid in doc["uncategorized"] if wid in known and wid not in placed]
    placed.update(uncategorized)
    uncategorized.extend(wid for wid in order if wid not in placed)
    return {"categories": categories, "uncategorized": uncategorized,
            "uncategorized_collapsed": doc["uncategorized_collapsed"]}


# Returns: The arrangement of workflow_ids, with deleted ids pruned and new ids Uncategorized.
#   category_problem is a warning for a damaged sidecar, else "". Reads never set a file aside.
def read_all(workflow_ids: Iterable[str]) -> dict:
    try:
        doc = _load()
        problem = ""
    except _DamagedStore:
        doc, problem = _blank(), CATEGORY_PROBLEM
    return {**_normalized_view(doc, workflow_ids), "category_problem": problem}


# Persists pruning after custom workflows are deleted. New ids remain absent until listed.
def prune(workflow_ids: Iterable[str]) -> None:
    if not store_path().exists():
        return
    known = set(workflow_ids)

    def change(doc):
        for category in doc["categories"]:
            category["workflows"] = [wid for wid in category["workflows"] if wid in known]
        doc["uncategorized"] = [wid for wid in doc["uncategorized"] if wid in known]

    _change(change)


# Creates a named, expanded, empty category. Returns: Its record.
def create_category(name: object) -> dict:
    flat = _name(name)

    def change(doc):
        _free_name(doc, flat)
        cid = f"cwc-{secrets.token_hex(5)}"
        while any(c["id"] == cid for c in doc["categories"]):
            cid = f"cwc-{secrets.token_hex(5)}"
        category = {"id": cid, "name": flat, "collapsed": False, "workflows": []}
        doc["categories"].append(category)
        return dict(category)

    return _change(change)


# Renames cid. Returns: Its record. Errors: KeyError for an unknown category.
def rename_category(cid: object, name: object) -> dict:
    category_id = _category_id(cid)
    flat = _name(name)

    def change(doc):
        category = _category(doc, category_id)
        _free_name(doc, flat, except_id=category_id)
        category["name"] = flat
        return dict(category)

    return _change(change)


# Deletes cid, never its workflows; its members join the end of Uncategorized in their old order.
# Returns: {"deleted": category, "moved": workflow ids}. Errors: KeyError for an unknown category.
def delete_category(cid: object) -> dict:
    category_id = _category_id(cid)

    def change(doc):
        category = _category(doc, category_id)
        moved = list(category["workflows"])
        doc["categories"].remove(category)
        doc["uncategorized"].extend(wid for wid in moved if wid not in doc["uncategorized"])
        return {"deleted": dict(category), "moved": moved}

    return _change(change)


# Sets a named or Uncategorized group's server-persisted collapsed state. Returns: Its record.
def set_collapsed(cid: object, collapsed: object) -> dict:
    category_id = "uncategorized" if cid == "uncategorized" else _category_id(cid)
    if not isinstance(collapsed, bool):
        raise ArrangementError("collapsed must be true or false.")

    def change(doc):
        if category_id == "uncategorized":
            doc["uncategorized_collapsed"] = collapsed
            return {"id": category_id, "collapsed": collapsed}
        category = _category(doc, category_id)
        category["collapsed"] = collapsed
        return dict(category)

    return _change(change)


# Moves wid to category_id ("" means Uncategorized), at the end of that group.
# Returns: category_id. Errors: KeyError for an unknown category.
def move_workflow(wid: object, category_id: object) -> str:
    workflow_id = _workflow_id(wid)
    if not isinstance(category_id, str):
        raise ArrangementError("Choose a workflow category or Uncategorized.")
    if category_id:
        _category_id(category_id)

    def change(doc):
        if category_id:
            _category(doc, category_id)
        for category in doc["categories"]:
            category["workflows"] = [x for x in category["workflows"] if x != workflow_id]
        doc["uncategorized"] = [x for x in doc["uncategorized"] if x != workflow_id]
        if category_id:
            _category(doc, category_id)["workflows"].append(workflow_id)
        else:
            doc["uncategorized"].append(workflow_id)
        return category_id

    return _change(change)


# Reorders wid within its current group, immediately before before; None means the end.
# Returns: The group's new workflow ids. Errors: ArrangementError when before is in another group.
def reorder_workflow(wid: object, before: object = None) -> list[str]:
    workflow_id = _workflow_id(wid)
    if before is not None:
        _workflow_id(before)
    if before == workflow_id:
        raise ArrangementError("Choose a different workflow to reorder before.")

    def change(doc):
        group = doc["uncategorized"]
        for category in doc["categories"]:
            if workflow_id in category["workflows"]:
                group = category["workflows"]
                break
        if before is not None and before not in group:
            implied_uncategorized = group is doc["uncategorized"] and all(
                before not in category["workflows"] for category in doc["categories"])
            if not implied_uncategorized:
                raise ArrangementError("Reorder within the workflow's current category.")
            group.append(before)
        group[:] = [x for x in group if x != workflow_id]
        index = len(group) if before is None else group.index(before)
        group.insert(index, workflow_id)
        return list(group)

    return _change(change)
