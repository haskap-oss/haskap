# harness/haskap_agents/run_tools.py
# Purpose: Haskap's tools for a run that lives in its conversation: show one of the run's
#   deliverables in the chat (in its own viewer, beneath Haskap's reply), propose a change to the
#   running plan as a card the person applies (bring an agent in after a step, move a step that
#   has not run to another machine, give it another model: harness.ui.run_changes), and pass a
#   note of the person's to a step (its next model request: harness.ui.host_runs.steer_folder).
#   Progress questions need no tool: the conversation's ledger, re-sent every turn, holds the
#   run's steps, spend and deliverables (harness.haskap_agents.ledger).
# Used by: harness.voice.call_tools (a deliverable put on the call's stage: find_deliverable),
#   harness.haskap_agents.planner (Planner.specs; Planner.add puts what the tools showed
#   and proposed on Haskap's reply), tests/haskap_agents/test_run_tools.py.
#
# Every tool works on the conversation's latest run (or the run it names), found where its
# start recorded it (ledger.run_folders). Nothing here changes a run: a proposal is only a card
# until the person applies it, and a note is only given to the step.

from __future__ import annotations

from pathlib import Path

from harness.haskap_agents import tools

SHOW_SCHEMA = {"type": "object", "properties": {
    "deliverable": {"type": "string", "description": "its name or id, as the ledger lists it"},
    "run": {"type": "string", "description": "the run's id; the latest run when left out"}},
    "required": ["deliverable"], "additionalProperties": False}
CHANGE_SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": ["agent", "machine", "model"]},
    "step": {"type": "string", "description": "the step it changes (or the one an agent goes "
                                              "after), by its name in the plan"},
    "agent": {"type": "string", "description": "kind agent: the agent's handle, as @critic"},
    "machine": {"type": "string", "description": "kind machine: the machine's name or id, or "
                                                 "local for this PC"},
    "model": {"type": "string", "description": "kind model: route/model, one the person has"},
    "why": {"type": "string", "description": "one short reason, shown on the card"}},
    "required": ["kind"], "additionalProperties": False}
NOTE_SCHEMA = {"type": "object", "properties": {
    "text": {"type": "string", "description": "the person's note, in their words"},
    "step": {"type": "string", "description": "the step's name; the one working now when "
                                              "left out"}},
    "required": ["text"], "additionalProperties": False}


# Returns: The folder of run ``run_id`` of ``conv`` (its latest run when ""), or None.
def run_folder(conv, run_id: str = "") -> Path | None:
    from harness.haskap_agents import ledger

    found = ledger.run_folders(conv)
    if run_id:
        return next((d for d in found if d.name == run_id), None)
    return found[-1] if found else None


# Returns: The finished deliverable of run ``folder`` that ``want`` names (its id, its name, part
#   of either, its step and name, or its kind), as {"id", "name", "entry", "kind", "version"};
#   else None.
def find_deliverable(folder: Path, want: str) -> dict | None:
    from harness.host import deliverables as dv

    w = " ".join(str(want or "").lower().split()).strip("\"'“”")
    rows = [(g, d) for g in dv.of_run(folder)["groups"] for d in g["deliverables"]
            if not d.get("pending")]
    for test in (lambda g, d: d["id"].lower() == w, lambda g, d: d["name"].lower() == w,
                 lambda g, d: w in d["name"].lower() or w in d["id"].lower(),
                 lambda g, d: w in f"{g.get('entry_name', '')} {d['name']}".lower(),
                 lambda g, d: w in str(d.get("kind_name") or "").lower()):
        hit = next(((g, d) for g, d in rows if test(g, d)), None)
        if hit is not None:
            return {"id": hit[1]["id"], "name": hit[1]["name"],
                    "entry": hit[0].get("entry_name") or hit[1].get("entry") or "",
                    "kind": hit[1].get("kind_name") or hit[1].get("kind") or "",
                    "version": hit[1].get("version") or 1}
    return None


# Returns: Haskap's run tools for conversation ``conv`` (a Planner); what they show and propose
#   this turn is kept on ``conv._this_turn`` ("shows", "proposals") for its reply.
def specs(conv) -> list[tools.Spec]:
    def show_deliverable(a: dict) -> tuple[str, bool]:
        folder = run_folder(conv, str(a.get("run") or ""))
        if folder is None:
            return "This conversation has no run with deliverables yet.", True
        got = find_deliverable(folder, str(a.get("deliverable") or ""))
        if got is None:
            return ("That run has no finished deliverable by that name yet; the ledger lists "
                    "the ones it has."), True
        shows = conv._this_turn.setdefault("shows", [])
        if not any(s["id"] == got["id"] and s["run_id"] == folder.name for s in shows):
            shows.append({"run_id": folder.name, **got})
        return (f"Shown beneath your reply: {got['name']} ({got['kind']}, version "
                f"{got['version']}), in its own viewer with Open in Deliverables. Say in one "
                "sentence what it is; do not copy its contents into your reply."), False

    def propose_change(a: dict) -> tuple[str, bool]:
        from harness.ui import run_changes

        folder = run_folder(conv)
        if folder is None:
            return "This conversation has no run to change.", True
        kind = str(a.get("kind") or "")
        agent = None
        if kind == "agent":
            from harness.ui import agents_page

            handle = str(a.get("agent") or "").lstrip("@").lower()
            agent = next((g for g in agents_page.joiners()["agents"]
                          if handle and handle in (g["handle"].lower(), g["id"].lower(),
                                                   g["name"].lower())), None)
            if agent is None:
                names = ", ".join("@" + g["handle"] for g in agents_page.joiners()["agents"])
                return f"There is no agent {handle!r}. The agents are: {names}.", True
        try:
            from harness.entries import signals

            working = [k for k, s in signals.collect(folder)["steps"].items()
                       if s["state"] == "working"]
        except Exception:  # noqa: BLE001 - the step working now is a default, never a need
            working = []
        try:
            rec = run_changes.propose(folder, kind, step=str(a.get("step") or ""), agent=agent,
                                      machine=str(a.get("machine") or ""),
                                      model=str(a.get("model") or ""),
                                      why=str(a.get("why") or ""), by="haskap", working=working)
        except run_changes.Refused as exc:
            return f"Not proposed: {exc}", True
        conv._this_turn.setdefault("proposals", []).append(
            {"run_id": folder.name, "id": rec["id"]})
        return (f"Proposed: {run_changes.title(rec)}. The person sees it as a card beneath your "
                "reply, with Apply and Not now; nothing changes until they apply it. Say in one "
                "sentence what it does. Do not ask them to confirm in words."), False

    def tell_step(a: dict) -> tuple[str, bool]:
        from harness.ui import host_runs

        folder = run_folder(conv)
        if folder is None:
            return "This conversation has no run to give a note to.", True
        code, out = host_runs.steer_folder(folder, str(a.get("text") or ""),
                                           str(a.get("step") or ""))
        if code >= 300:
            return f"Not given: {out.get('error_en') or out.get('error')}", True
        return (f"Given to {out.get('step')}: it goes into its next model request, and the "
                "chat shows a quiet line when it does."), False

    return [
        tools.Spec("show_deliverable", "Show one of the run's deliverables in the chat, beneath "
                   "your reply, in its own viewer (a document formatted, code as its change, "
                   "images, PDFs and tables in theirs), when the person asks to see it.",
                   SHOW_SCHEMA, show_deliverable),
        tools.Spec("propose_change", "Propose a change to the running plan as a card the person "
                   "applies: bring an agent in after a step (kind agent), move a step that has "
                   "not run yet to another machine (kind machine), or give it another model (kind "
                   "model). A step that has run already cannot change: offer to do it again in a "
                   "second round instead.", CHANGE_SCHEMA, propose_change),
        tools.Spec("tell_step", "Give the person's note to a step of the run (the one working "
                   "now unless they name one): it goes into that step's next model request.",
                   NOTE_SCHEMA, tell_step),
    ]


__all__ = ("find_deliverable", "run_folder", "specs")
