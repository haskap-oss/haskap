# harness/decide/image_inspection.py
# Purpose: Finds the pictures attached to a Task Planner conversation, checks them before a run, and keeps them with the run.
# Used by: harness.agents.spec, harness.cli, harness.context.planner_context,
#   harness.ui.{server,troubleshooting}, harness.workflow.v4.
# The Task Planner sees every picture of its conversation itself: its chain holds only models
# that read images (the spec profile needs vision), and each turn sends the normalised copy
# of each picture as an image (harness.agents.spec). What the task needs of a picture is
# written into the task by the planner; builders and reviewers read that text and are not
# sent the picture. The original stays with the conversation and is copied into each run
# (link_into_run).

from __future__ import annotations

import contextlib
import hashlib
import shutil
from contextvars import ContextVar
from pathlib import Path

# The run's audit log while a spec turn is in progress, so a call of the turn is on that
# run's record without every caller carrying it (`harness.agents.spec.metered_run` sets it).
AUDIT: ContextVar = ContextVar("image_inspection_audit", default=None)


# Returns: The SHA-256 hex digest of a file, read in 1 MiB chunks.
# Errors: OSError when the file cannot be read.
def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns: Every picture the person attached to the conversation, in the order sent, with the
#   turn that carried it; unreadable records are skipped.
def images_of(tickets_root: Path, session) -> list[tuple[dict, object]]:
    from harness.decide import attachments

    out = []
    for turn in session.turns:
        if turn.who != "human":
            continue
        for att_id in turn.attachments:
            try:
                rec = attachments.load(tickets_root, att_id)
            except attachments.AttachmentError:
                continue
            if rec.get("kind") == "image":
                out.append((rec, turn))
    return out


# Returns: (attachment id, normalised copy) of each picture of the conversation that is
#   ready, in the order sent: what the Task Planner is shown.
def shown_to_planner(tickets_root: Path, session) -> list[tuple[str, Path]]:
    from harness.decide import attachments

    out = []
    for att, _turn in images_of(tickets_root, session):
        p = attachments.root_of(tickets_root) / att["id"] / attachments.NORMALISED
        if att.get("state") == "ready" and p.is_file():
            out.append((att["id"], p))
    return out


# Returns: True when the conversation has pictures or the Task Planner's recommendation says
#   the work needs vision (shown on the setup page; it changes no model).
def task_has_images(tickets_root: Path, session) -> bool:
    return bool(images_of(tickets_root, session)) or "vision" in (
        (getattr(session, "recommendation", None) or {}).get("needs") or ())


# Returns: How the picture belongs to the task: the message it was attached to (its time and up
#   to 200 characters of its words) and the conversation and its objective.
def relationship(session, att: dict, turn=None) -> str:
    if turn is None:
        turn = next((t for t in session.turns if att.get("id") in t.attachments), None)
    said = " ".join((turn.text if turn is not None else "").split())
    if len(said) > 200:
        said = said[:200] + "..."
    return (f"attached by the person to their message of {(turn.ts if turn is not None else '')[:19]}"
            + (f" (\"{said}\")" if said else "")
            + f" in conversation {session.session_id}, about: "
            + " ".join((session.objective or "").split())[:160])


# Lists why a run from this ticket cannot start with its pictures; checked at Start and at
#   resume before any role runs.
# Returns: One sentence per picture of the ticket's conversation whose stored bytes no longer
#   match their digest, or whose digest the task text does not record; [] when the ticket has
#   no conversation or all are in order.
def start_problems(tickets_root: Path, ticket_path: str | Path) -> list[str]:
    from harness.decide import attachments, spec_session

    sid = spec_session.session_id_for_ticket(tickets_root, ticket_path)
    if not sid:
        return []
    session = spec_session.load(tickets_root, sid)
    try:
        task = Path(ticket_path).read_text(encoding="utf-8")
    except OSError:
        task = ""
    out = []
    for att, _turn in images_of(tickets_root, session):
        d = attachments.root_of(tickets_root) / att["id"]
        name = att["name"]
        try:
            changed = _sha256(d / "original") != att["sha256"]
        except OSError:
            changed = True
        if changed:
            out.append(f"{name}: the stored picture no longer matches its recorded digest "
                       f"({att['sha256'][:16]}); it cannot be used as the person attached it")
        elif att["sha256"][:16] not in task:
            out.append(f"{name}: the task does not record this picture (its digest "
                       f"{att['sha256'][:16]} is not in the task's notes), so builders and "
                       "reviewers would not be told what it shows. Ask the Task Planner to "
                       "write the task again")
    return out


# Keeps each picture of the ticket's conversation with the run: the original, the normalised
#   copy the Task Planner was shown and its record, under <run>/attachments/<id>/ (files that
#   cannot be copied are skipped).
# Returns: One row per picture: attachment_id, filename, sha256, attached_to, original_kept.
def link_into_run(*, tickets_root: Path, ticket_path: str | Path, run_dir: Path) -> list[dict]:
    from harness.decide import attachments, spec_session

    sid = spec_session.session_id_for_ticket(tickets_root, ticket_path)
    if not sid:
        return []
    session = spec_session.load(tickets_root, sid)
    rows = []
    for att, turn in images_of(tickets_root, session):
        src = attachments.root_of(tickets_root) / att["id"]
        dest = Path(run_dir) / "attachments" / att["id"]
        dest.mkdir(parents=True, exist_ok=True)
        for f in ("original", attachments.NORMALISED, "record.json"):
            with contextlib.suppress(OSError):
                shutil.copy2(src / f, dest / f)
        rows.append({"attachment_id": att["id"], "filename": att["name"],
                     "sha256": att["sha256"], "attached_to": relationship(session, att, turn),
                     "original_kept": f"attachments/{att['id']}/original"})
    return rows
