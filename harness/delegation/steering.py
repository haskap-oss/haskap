# harness/delegation/steering.py
# Purpose: Live steering: messages a person sends to a run while it works.
# Used by: harness.agents.sdk_stages, harness.cli, harness.ui.server.
#
# The page appends an instruction to steering.jsonl beside the run (the UI
# server allows only the signed-in owner); the run reads it every POLL_SECONDS
# and applies it:
#   * stop_helper: cancel a helper and everything it started;
#   * redirect_helper: stop a helper with new instructions, which its parent
#     reads in the helper's result and acts on;
#   * note: a clarification given to every role call that starts afterwards,
#     at the head of its task;
#   * revision: only recorded. A change to the accepted task's scope,
#     permissions or spending takes effect only through the page's task
#     revision and approval.
# Pausing the whole run is the run's stop. Every instruction applied is an
# audit event. Nothing here calls a model.

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from contextvars import ContextVar
from pathlib import Path

FILE = "steering.jsonl"
ACTIONS = ("stop_helper", "redirect_helper", "note", "revision")
POLL_SECONDS = 2.0


# Appends one instruction for a running run to its steering.jsonl (text cut to
# 4000 characters, by to 200).
# Returns: The record written.
# Errors: Raises ValueError for an unknown action, a note, redirect or
#   revision without text, or a stop or redirect without node_id; OSError
#   through writing.
def append(run_dir: Path, action: str, **fields) -> dict:
    if action not in ACTIONS:
        raise ValueError(f"unknown steering action {action!r}")
    text = str(fields.get("text") or "")[:4000]
    annotation = fields.get("annotation") if isinstance(fields.get("annotation"), dict) else None
    board_post = fields.get("board_post") if isinstance(fields.get("board_post"), dict) else None
    if action in ("note", "redirect_helper", "revision") and not text.strip() and annotation is None:
        raise ValueError("say what the run should know")
    if action in ("stop_helper", "redirect_helper") and not str(fields.get("node_id") or ""):
        raise ValueError("name the helper")
    if annotation is not None and len(json.dumps(annotation)) > 60000:
        raise ValueError("the annotation is too large")
    if board_post is not None and len(json.dumps(board_post)) > 60000:
        raise ValueError("the board post is too large")
    rec = {"at": time.time(), "action": action, "node_id": str(fields.get("node_id") or ""),
           "text": text, "by": str(fields.get("by") or "")[:200]}
    if annotation is not None:
        rec["annotation"] = annotation
    if board_post is not None:
        rec["board_post"] = board_post
    p = Path(run_dir) / FILE
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
    return rec


# Returns: Every steering record of the run, in order; [] when the file cannot
#   be read, and a line that is not JSON is skipped.
def read(run_dir: Path) -> list[dict]:
    p = Path(run_dir) / FILE
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines:
        with contextlib.suppress(ValueError):
            out.append(json.loads(ln))
    return out


# The run's side: applies instructions as they arrive (applied counts the
# records already handled) and holds the notes later role calls start with.
class Steering:
    # Inputs: tree is the delegation tree helpers are cancelled in; audit receives
    #   steering_applied events. Either may be None.
    def __init__(self, run_dir: Path, tree=None, audit=None):
        self.run_dir, self.tree, self.audit = Path(run_dir), tree, audit
        self.applied = 0
        self.notes: list[str] = []
        self.annotations: list[dict] = []
        self.board_posts: list[dict] = []

    # Applies the steering records written since the last call: stop and redirect
    # cancel the helper in the tree (a redirect also sets its error to the
    # person's words), a note is kept for preface(), a revision is only recorded.
    # Returns: The new records.
    # Side effects: One steering_applied audit event per record, with its outcome
    #   (audit failures ignored).
    def apply_new(self) -> list[dict]:
        from harness.record import events

        recs = read(self.run_dir)
        new = recs[self.applied:]
        self.applied = len(recs)
        for r in new:
            action, nid, text = r.get("action"), r.get("node_id", ""), r.get("text", "")
            outcome = "applied"
            if action in ("stop_helper", "redirect_helper"):
                ok = self.tree.cancel_by_id(nid) if self.tree is not None else False
                if ok and action == "redirect_helper" and self.tree is not None:
                    node = self.tree.nodes.get(nid)
                    if node is not None:
                        node.error = f"stopped by the person running this, who says: {text}"
                outcome = "applied" if ok else "no such running helper"
            elif action == "note":
                self.notes.append(text)
                if isinstance(r.get("annotation"), dict):
                    self.annotations.append(r["annotation"])
                if isinstance(r.get("board_post"), dict):
                    self.board_posts.append(r["board_post"])
            elif action == "revision":
                outcome = "recorded; a change of scope, permissions or spending needs approval"
            if self.audit is not None:
                with contextlib.suppress(Exception):
                    self.audit.record(events.SteeringApplied(
                        action=str(action), node_id=nid, text=text[:2000], outcome=outcome))
        return new

    # Returns: The notes block a role call starting now is told first, or "".
    def preface(self) -> str:
        if not self.notes and not self.annotations and not self.board_posts:
            return ""
        text = ("NOTES FROM THE PERSON RUNNING THIS (they apply to your work; they do not "
                "change what you may do):\n" + "\n".join(f"- {n}" for n in self.notes) + "\n\n")
        if self.annotations:
            text += ("ANNOTATIONS FROM THE PERSON (each anchor's artifact and version are "
                     "recorded; all anchors belong to the note):\n"
                     + "\n".join(json.dumps(a, sort_keys=True) for a in self.annotations) + "\n\n")
        if self.board_posts:
            text += ("TYPED POSTS FROM THE PERSON ON THE SHARED BOARD:\n"
                     + "\n".join(json.dumps(p, sort_keys=True) for p in self.board_posts) + "\n\n")
        return text

    # Applies new instructions every POLL_SECONDS until cancelled; errors are
    # ignored.
    async def watch(self) -> None:
        while True:
            with contextlib.suppress(Exception):
                self.apply_new()
            await asyncio.sleep(POLL_SECONDS)


STEERING: ContextVar[Steering | None] = ContextVar("haskap_steering", default=None)
