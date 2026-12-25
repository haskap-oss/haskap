# harness/haskap_agents/schedule_workflow.py
# Purpose: "Run this every morning", said in a chat: Haskap proposes a schedule of one of the person's
#   saved workflows (schedule_workflow) on a card, and it is kept once they confirm it; in Full auto
#   Haskap keeps it itself, and the card says so, unless an entry of it has something only the person
#   can confirm: the card has its words, and waits. Asked to stop, it pauses the workflow's schedules.
#   Only ever on the person's own words.
# Used by: harness.haskap_agents.planner (its tools, turn_note), harness.ui.agents_routes (POST
#   /api/agents/c/<id>/schedule), harness/ui/page/new_planner.js npSchedule (the card, from the view's
#   "schedules"), tests/haskap_agents/test_schedule_workflow.py. What runs it:
#   harness.ui.workflow_schedules.
#
# Kept in the conversation's record:
#   schedules: [{id: "s1", workflow, name, rule (with "at", as it is shown), inputs, project,
#                project_name, model, model_name, max_usd, at, state: open|set|refused,
#                confirm ([{entry, name, text}]: what Schedule it confirms for all its runs), changed
#                (those words are others than the person had read when they pressed it),
#                by (haskap: in Full auto; person), schedule (its id, once set)}]

from __future__ import annotations

import time
from pathlib import Path

from harness.haskap_agents import tools
from harness.record import schedule_times
from harness.record import workflow_schedules as store

SCHEMA = tools._obj({
    "asked": {**tools._STR, "description": "Their exact words asking for it"},
    "workflow": {**tools._STR, "description": "The saved workflow's id"},
    "when": {**tools._STR, "description": "Such as \"weekdays 08:00\""},
    "inputs": {"type": "object", "additionalProperties": {"type": "string"}},
    "model": tools._STR, "max_usd": {"type": "number"},
    "off": {"type": "boolean", "description": "true: pause them"}}, ["asked", "workflow"])


# Returns: What Haskap is told of the schedules ``rows`` of a workflow, "" for none.
def _have(rows: list[dict]) -> str:
    return "; ".join(schedule_times.line(r["rule"]) + (" (paused)" if r.get("paused") else "")
                     for r in rows)


# Returns: The tool that proposes, sets or pauses a schedule for conversation ``conv``.
def specs(conv) -> list[tools.Spec]:
    def schedule_workflow(a: dict) -> tuple[str, bool]:
        from harness.haskap_agents import acting, standing, workflow_recipes
        from harness.record import saved_workflows
        from harness.ui import workflow_schedules

        if standing.person_source(conv, str(a.get("asked") or "")) is None:
            return ("Not scheduled: only the person decides this. Give their exact words asking for "
                    "it from one of their messages."), True
        rec = saved_workflows.find(str(a.get("workflow") or ""))
        if rec is None:
            return workflow_recipes.not_found(a.get("workflow")), True
        had = store.every(rec["id"])
        if a.get("off") is True:
            for r in had:
                store.pause(r["id"], True)
            return (f"Paused: {rec['name']} does not run by itself any more ({_have(had)}). They can "
                    "have it go on, or delete it, on its card (Agents and workflows, Workflows)."
                    if had else f"{rec['name']} has no schedule."), False
        try:
            rule = schedule_times.parse(str(a.get("when") or ""))
        except schedule_times.ScheduleTimeError as exc:
            return f"Not scheduled: {exc}.", True
        if schedule_times.following(rule, time.time()) is None:
            return "Not scheduled: that time has passed. Ask the person for another one.", True
        inputs = a.get("inputs") if isinstance(a.get("inputs"), dict) else {}
        _values, missing = store.filled(rec, inputs)
        if missing:
            return (f"{rec['name']} asks for {', '.join(missing)}: ask the person, then call this "
                    "again with inputs."), True
        project = conv.doc.get("project") if isinstance(conv.doc.get("project"), dict) else {}
        path = str(project.get("path") or "")
        body = {"workflow": rec["id"], "when": rule, "inputs": inputs,
                "model": str(a.get("model") or ""), "max_usd": a.get("max_usd")}
        body, problem = workflow_schedules.filled_in(
            rec, body, path if path and Path(path).is_dir() else "", str(conv.doc["connection"]))
        if problem:
            return f"Not scheduled: {problem}", True
        row = {**{k: body[k] for k in ("workflow", "inputs", "project", "model", "max_usd")},
               "name": rec["name"], "rule": schedule_times.shown(rule), "at": time.time(),
               "project_name": Path(body["project"]).name if body["project"] else "",
               "model_name": workflow_schedules.model_name(body["model"]), "state": "open",
               "confirm": workflow_schedules.asks_of(rec)}
        # (What an entry has the person confirm is theirs alone, in Full auto too.)
        full = acting.mode() == "full_auto"
        auto = full and not row["confirm"]
        with conv.mu:
            rows = conv.doc.setdefault("schedules", [])
            if any(r["state"] == "open" and r["workflow"] == rec["id"]
                   and r["rule"] == row["rule"] for r in rows):
                return "That one waits for the person already: only they confirm it.", True
            row["id"] = f"s{len(rows) + 1}"
            rows.append(row)
        more = f" It already runs {_have(had)}; say so." if had else ""
        when = schedule_times.line(rule)
        if auto:
            why = _set(row, "haskap")
            if why:
                with conv.mu:
                    rows.remove(row)
                return f"Not scheduled: {why}", True
        conv.add("system", f"Haskap schedules {rec['name']}: {when}", schedule=row["id"])
        if auto:
            return (f"Scheduled: {rec['name']} runs {when}, while Haskap is running. The person is "
                    f"shown it, and can change it on the workflow's card.{more} Say it in a "
                    "sentence."), False
        if full:
            more += (f" {', '.join(c['name'] for c in row['confirm'])} asks for the person's own "
                     "confirmation, which only they can give, in Full auto too.")
        return (f"Proposed: the person is shown a card with {rec['name']} running {when}, and it is "
                f"scheduled once they confirm it there.{more} Say so in a sentence; do not say it is "
                "scheduled."), False

    return [tools.Spec("schedule_workflow", (
        "Have a saved workflow run by itself at set times, or stop that; only when they ask."),
        SCHEMA, schedule_workflow)]


# Keeps the schedule that ``row`` of a conversation's record proposes (``by`` whom), and marks it set;
#   ``confirmed``: what the person read on its card and confirmed by their press ({entry: its words}).
#   When its entries ask something else now, the card stays, with those words.
# Returns: "", or why it was not kept, in the person's language.
def _set(row: dict, by: str, confirmed: dict | None = None) -> str:
    from harness.ui import workflow_schedules

    code, out = workflow_schedules.keep({
        **{k: row[k] for k in ("workflow", "inputs", "project", "model", "max_usd")},
        "when": row["rule"], "confirmed": confirmed}, row["project"], row["model"])
    if out.get("confirm"):
        row.update(confirm=out["confirm"], changed=True)
        return ""
    if code != 200:
        return str(out.get("error") or "")
    row.update(state="set", by=by, schedule=out["row"]["id"])
    return ""


# The person's answer to the card of schedule ``sid`` in conversation ``cid``: ``yes`` keeps it;
#   ``confirmed``: what the card had them read and confirm with it ({entry: its words}).
# Errors: AgentError when it was answered already, or cannot be kept (its card then stays).
def answer(cid: str, sid: str, yes: bool, confirmed: dict | None = None, *,
           root: Path | None = None) -> None:
    from harness.haskap_agents import planner
    from harness.haskap_agents.conversation import AgentError, load
    from harness.ui.words import tr

    conv = load(planner.Planner, cid, root)
    with conv.mu:
        row = next((r for r in conv.doc.get("schedules") or []
                    if r.get("id") == sid and r.get("state") == "open"), None)
        if row is None:
            raise AgentError(tr("That was answered already."))
        if not yes:
            row["state"] = "refused"
        elif why := _set(row, "person", confirmed):
            raise AgentError(why)
    conv.save()


# Returns: What conversation ``conv`` is told this turn of what the person answered to its schedules;
#   "" when nothing changed.
def note(conv) -> str:
    said = [f"\"{r['name']}\" {schedule_times.line(r['rule'])}: "
            + ("scheduled" if r["state"] == "set" else "they chose not now")
            for r in conv.doc.get("schedules") or [] if r.get("state") != "open"
            and r.get("by") != "haskap"]
    return conv.given.once("schedules", "[Schedules] The person answered: " + "; ".join(said)
                           + ".\n\n") if said else ""


__all__ = ("answer", "note", "specs")
