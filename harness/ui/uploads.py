# harness/ui/uploads.py
# Purpose: An upload to the Library (the chat box's Attach, Upload files, and a file dropped on
#   it: POST /api/attachments), with the rule for a name already in the Library: the same bytes
#   are the same file (nothing is copied; the existing one is used); a different file of the same
#   name is asked about (Keep both: "budget (1).xlsx"; Replace: the new file takes the name and
#   the old entry leaves the Library, while whatever used it keeps its own copy), or, with
#   "Ask when a file with the same name is uploaded" off (Settings, Storage), kept as the next
#   free number and said in the corner notification.
# Used by: harness.ui.server (UIState.upload_attachment, POST /api/attachments/same-names,
#   GET/POST /api/uploads/settings), tests/ui/test_uploads.py.
#
# POST /api/attachments {name, data (base64), duplicate: "ask" | "keep_both" | "replace"}:
#   202 the new attachment's record (+ "renamed": {from, to, auto} when it was numbered,
#       + "replaced": [names] when it replaced an entry);
#   200 {"same": true, "message", "item" (the Library item, as the picker keeps it),
#       "attachment" (a record not sent yet that holds those bytes, to use as it is; or null)};
#   409 {"duplicate": true, "name", "message", "keep_both_name", "existing"}: asked, nothing kept.

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from harness.ui.words import tr


# Returns: The Library's items (harness.record.library.index) for ``state``'s places.
def _rows(state) -> list[dict]:
    from harness.record import library
    from harness.ui import library_view

    return library.index(library_view.roots(state), state.tickets_root)


# Returns: An item as a draft's Library chip keeps it: {id, name, kind_name, size}.
def _chip(row: dict) -> dict:
    from harness.record import library_inputs

    return {"id": row["id"], "name": row.get("name") or "", "size": int(row.get("size") or 0),
            "kind_name": library_inputs.kind_name(row)}


# Returns: The attachment records under ``tickets_root`` holding bytes ``sha`` that were not
#   sent with a message yet (newest first): those that can be sent as they are, or (``usable``
#   False) any, a failed one too.
def _unsent(tickets_root: Path, sha: str, usable: bool = True) -> list[dict]:
    from harness.documents import attachments

    out = []
    folder = attachments.root_of(tickets_root)
    if not folder.is_dir():
        return out
    for d in folder.iterdir():
        try:
            rec = json.loads((d / "record.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("sha256") == sha and not rec.get("session_id") \
                and (not usable or rec.get("state") in ("ready", "partial", "processing")):
            out.append(rec)
    return sorted(out, key=lambda r: str(r.get("uploaded") or ""), reverse=True)


# Takes Library entry ``row`` out of the Library for the upload ``rec`` of the same name: an
#   entry that is only an upload never sent is deleted; any other (or one that cannot be
#   deleted) is marked replaced (harness.record.library.mark_replaced), its file kept for what used it.
def _replace(state, row: dict, rec: dict) -> None:
    from harness.documents import attachments
    from harness.record import library

    uses = row.get("uses") or []
    only_unsent = bool(uses) and all(u.get("kind") == "conversation"
                                     and not u.get("conversation_id") for u in uses)
    if only_unsent:
        olds = [o for o in _unsent(state.tickets_root, str(row.get("sha256") or row["id"]),
                                   usable=False) if o.get("id") != rec.get("id")]
        try:
            for old in olds:
                attachments.discard(state.tickets_root, old["id"])
        except attachments.AttachmentError:
            olds = []
        if olds:
            return
    library.mark_replaced(row, rec)


# Answers one upload (see the header).
def answer(state, length: int, stream) -> tuple[int, dict]:
    import base64
    import binascii

    from harness.documents import attachments
    from harness.record import library, same_name

    limits = state.config.attachments.limits()
    if length <= 0:
        return 400, {"error": tr("The file is empty."), "kind": "attachment"}
    if length > limits.max_bytes * 4 // 3 + 4096:
        return 413, {"error": tr("The file is too large to attach: {supported}",
                                 supported=attachments.supported_sentence(limits)),
                     "kind": "attachment"}
    try:
        body = json.loads(stream.read(length))
        name = str(body.get("name") or "")
        data = base64.b64decode(str(body.get("data") or ""), validate=True)
    except (ValueError, binascii.Error, AttributeError):
        return 400, {"error": tr("The upload could not be read."), "kind": "attachment"}
    choice = str(body.get("duplicate") or "ask")
    if choice not in ("ask", "keep_both", "replace"):
        choice = "ask"
    clean = attachments._clean_name(name)
    if data:
        try:
            # The kind is checked first: a file Haskap does not take is refused as before.
            attachments.kind_of(clean, data, limits)
        except attachments.AttachmentError as exc:
            return 415, {"error": str(exc), "kind": "attachment"}
        sha = hashlib.sha256(data).hexdigest()
        try:
            rows = _rows(state)
        except Exception:  # noqa: BLE001 - a Library that cannot be read takes the upload as new
            rows = []
        same = next((r for r in rows if r.get("sha256") == sha), None)
        if same is not None:
            unsent = _unsent(state.tickets_root, sha)
            return 200, {"same": True, "message": tr("That file is already in your Library."),
                         "item": _chip(same),
                         "attachment": unsent[0] if unsent else None}
        dups = [r for r in rows if str(r.get("name") or "").lower() == clean.lower()]
        ask = same_name.ask_on_upload()
        if dups and ask and choice == "ask":
            return 409, {"duplicate": True, "name": clean, "kind": "duplicate",
                         "message": tr("“{name}” is already in your Library.", name=clean),
                         "keep_both_name": same_name.free_name(clean, [r.get("name") or ""
                                                                      for r in rows]),
                         "existing": _chip(dups[0])}
        if dups and (choice == "keep_both" or not ask):
            new = same_name.free_name(clean, [r.get("name") or "" for r in rows])
            try:
                rec = attachments.start(state.tickets_root, new, data, limits)
            except attachments.AttachmentError as exc:
                return 415, {"error": str(exc), "kind": "attachment"}
            library.unreplace(sha)
            return 202, {**rec, "renamed": {"from": clean, "to": new, "auto": not ask}}
        try:
            rec = attachments.start(state.tickets_root, clean, data, limits)
        except attachments.AttachmentError as exc:
            return 415, {"error": str(exc), "kind": "attachment"}
        library.unreplace(sha)
        if dups and choice == "replace":
            for r in dups:
                _replace(state, r, rec)
            return 202, {**rec, "replaced": [str(r.get("name") or "") for r in dups]}
        return 202, rec
    try:
        rec = attachments.start(state.tickets_root, name, data, limits)
    except attachments.AttachmentError as exc:
        return 415, {"error": str(exc), "kind": "attachment"}
    return 202, rec


# Returns: (200, {"taken": [the names of ``body``'s "names" already in the Library]}), compared
#   without regard to case; the chat box asks before uploading several files.
def same_names(state, body: dict) -> tuple[int, dict]:
    from harness.documents import attachments
    from harness.record import same_name

    names = body.get("names") if isinstance(body, dict) else None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return 400, {"error": tr("Give the files' names."), "kind": "input"}
    try:
        have = {str(r.get("name") or "").lower() for r in _rows(state)}
    except Exception:  # noqa: BLE001 - nothing known to be taken
        have = set()
    return 200, {"taken": [n for n in names[:200] if attachments._clean_name(n).lower() in have],
                 "ask": same_name.ask_on_upload()}


# GET /api/uploads/settings: (200, {"ask_same_name"}).
def settings_view() -> tuple[int, dict]:
    from harness.record import same_name

    return 200, {"ask_same_name": same_name.ask_on_upload()}


# POST /api/uploads/settings {ask_same_name}: saved. (400 for a value that is not true or false.)
def save_settings(body: dict) -> tuple[int, dict]:
    from harness.record import same_name

    try:
        return 200, same_name.set_ask_on_upload((body or {}).get("ask_same_name"))
    except TypeError as exc:
        return 400, {"error": str(exc), "kind": "input"}
