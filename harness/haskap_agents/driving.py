# harness/haskap_agents/driving.py
# Purpose: Haskap drives a run live: after each step of a plan it looks
#   at what came of it against the goal (after the last, at all the run made against each part of
#   "done when") and lets the run go on, leaves the next step a note, changes
#   what is left of the plan, or stops it; it also looks in on a step that has gone quiet, on
#   one that goes on and on, on one that takes far longer than expected, and on a run at its
#   spending limit. The approval mode decides how much it does by itself: in Full auto it
#   changes the plan and raises the run's limits; in the others the run is paused and the person is
#   asked, with a card in the chat.
# Used by: harness.ui.server (Driver, started with it), harness.ui.host_runs (answered: the person's
#   answer to a change), tests/haskap_agents/test_driving.py.
#
# How one look goes: the run waits (harness.host.live_driving); a new, short session on the
# conversation's model is shown the ledger, the plan as it is now and what the step made (digest),
# reads the catalog when it wants another step, and calls ``decide`` once. What it decides is checked
# here before it counts (harness.host.replan, the catalog, the person's licences, installs, accounts):
# a change that cannot be made is answered with why, in the same session. A look that fails never holds
# the run: it goes on as planned, and the record says so.
#
# A step of a route that runs beside others is looked at as it ends, while the others go on: its
# route alone waits, also for the person's answer, and only its own steps can change there.
#
# What holds it:
#   * The goal, the checks and the person's decision at the end are no change's to make; what has run
#     stays as it is.
#   * A step it puts in needs nothing from the person: its entry is installed, its licence and
#     accounts settled. One that can act in the real world (risk R3), or that asks the person to
#     confirm its use, is asked about in every mode.
#   * CHANGES changes a run. Past them it asks the person, and in Full auto raises that limit by
#     itself, saying so. The workflow's own bound on step runs (harness.host.workflow
#     .HARD_MAX_STEPS) and the day's spending cap for keys hold whatever the mode.
#   * One step is done again at most REDOES times.

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from pathlib import Path

from harness.haskap_agents import catalog_view, hosting, tools
from harness.haskap_agents.conversation import skill
from harness.host import live_driving, replan, step_time
from harness.host import workflow as hw

_log = logging.getLogger(__name__)

# Why a changed file is not in the change (harness.host.own_view), for the model that drives the run.
_LEFT_OUT = {"ignored": "the project's .gitignore leaves it out", "own_repository": "a Git repository of its own",
             "unread": "not read", "not_taken": "changed in the copy, but not in the checked change",
             "otherwise": "in the checked change, but not as the copy has it now"}
CHANGES = 5
REDOES = 3
LOOK_SECONDS = 420.0
# A step that has given no sign of life for this long is looked in on, once a visit.
QUIET_SECONDS = 600.0
TICK_SECONDS = 1.0
QUIET_EVERY = 30.0
# A step that has made this many model requests, or run this many commands, in one visit without
# ending is looked in on, and again each time that has doubled: one going round in circles is never
# quiet. (A plan's own client, Claude Code on a Claude plan, makes its requests itself: its commands
# are what Haskap sees of it.)
BUSY_REQUESTS = 60
# The looks at a step still working: it can be let work on, given a note, or held.
WORKING = ("quiet", "busy", "long", "member")
# How long ago a member of a team may have ended to be looked at (an older one was, or its leader has
# gone on with it).
MEMBER_SECONDS = 600.0
# How long a run stopped at a step of a route may take to stop: the routes beside it end their steps.
ROUTES_SECONDS = 6 * 3600.0
# How much of what a step made is shown: a text, the change, a failure's words.
TEXT_CHARS = 5000
# (Data, such as an agent's own log of its work, is told by its start alone: the rest of what it
# did is in its commands and the change, and what its last commands gave is told beside it.)
DATA_CHARS = 600
# How many of the last answers in an agent's own log are told, and the end of each shown.
ANSWERS = 4
ANSWER_CHARS = 700
# After the last step, what each earlier step made is shown too, this much of each.
EARLIER_CHARS = 2000
DIFF_LINES = 220
DIFF_CHARS = 16_000
LINE_CHARS = 400
# A look is a session of its own, given the ledger and this much at most: what it costs does not grow
# with the conversation or the run.
DIGEST_CHARS = 36_000
# The most of what Haskap decided in a run that the next look is told.
DECIDED = 8
VERDICTS = ("go_on", "note", "change", "stop")

_S = {"type": "string"}
DECIDE_SCHEMA = tools._obj({
    "verdict": {"type": "string", "enum": list(VERDICTS)},
    "why": {**_S, "maxLength": 300, "description": "One short sentence for the person: what you saw "
            "and what follows from it"},
    "note": {**_S, "maxLength": 1200, "description": "verdict note: what the next step must know"},
    "changes": {"type": "array", "maxItems": 4, "items": tools._obj({
        "kind": {"type": "string", "enum": list(replan.KINDS)},
        "step": {**_S, "description": "redo, drop, change, split: the step's id, as listed"},
        "after": {**_S, "description": "add: the id of the step it goes after; left out for now. "
                  "Several added after the same step run in the order listed"},
        "entry": {**_S, "description": "add: the catalog entry that does it"},
        "entry_point": _S,
        "does": {**_S, "description": "add, change: what the step does, in a sentence"},
        "title": {**_S, "description": "add: its short name, two to four words"},
        "minutes": {**tools.STEP_MINUTES, "description": "add: how many minutes of work you expect"},
        "routes": {"type": "array", "minItems": 2, "maxItems": hw.MAX_ROUTES, "items": tools._obj({
            "title": {**_S, "description": "The part's short name"},
            "steps": {"type": "array", "minItems": 1, "maxItems": 4, "items": tools._obj({
                "entry": _S, "entry_point": _S, "does": _S, "title": _S,
                "minutes": tools.STEP_MINUTES}, ["entry", "does"])}}, ["title", "steps"]),
            "description": "split: the parts that run at the same time in its place"},
        "model": {**_S, "description": "change: route/model it runs on"},
        "note": {**_S, "description": "redo: what to do differently this time"}}, ["kind"]),
        "description": "verdict change: the smallest change that does it"}}, ["verdict", "why"])


# ----------------------------------------------------------------- what it is shown

def _cut(text, n: int) -> str:
    s = str(text or "").strip()
    return s if len(s) <= n else s[:n] + f"\n[... {len(s) - n:,} more characters]"


# Returns: What the last commands of an agent gave (the end of each, where a test run says how it
#   went), read from its own log ``text``: a JSON document whose "messages" hold a "tool" message for
#   each answer, as the chat protocol of most agents has them. "" for any other data. ``clean``: done to
#   each answer before it is cut.
def _answers(text: str, clean=str) -> str:
    try:
        rows = json.loads(text).get("messages")
        said = [clean(str(m["content"]).strip()) for m in rows
                if m.get("role") == "tool" and isinstance(m.get("content"), str)]
    except (ValueError, AttributeError, TypeError, KeyError):
        return ""
    return "\n---\n".join(s if len(s) <= ANSWER_CHARS else "[...] " + s[-ANSWER_CHARS:]
                          for s in said[-ANSWERS:] if s)


def _workflow(folder: Path) -> dict:
    from harness.host import run_files

    got = run_files.read_json(Path(folder) / run_files.HOST_DIR / run_files.WORKFLOW)
    return got if isinstance(got, dict) else {}


# Returns: How long step ``n`` of run ``folder`` took the last time, against what was expected, as
#   text; "" when either is not known.
def _took(folder: Path, n: dict) -> str:
    runs = step_time.runs_by_node(step_time.estimate._jsonl(folder / "audit.jsonl", events=step_time.RUNS)).get(str(n.get("id"))) or []
    a, b = (step_time.epoch(runs[-1][k]) for k in ("start", "end")) if runs else (None, None)
    got = step_time.of_node(n, folder.parent, folder.name) if a is not None and b is not None else None
    return (f" It took {step_time.words(b - a)}; {step_time.words(got['seconds'])} was expected."
            if got else "")


# Returns: What came of step ``ask["at"]`` of run ``folder`` and what is left, as text, no secret in it: an
#   agent may have copied a key the run was given anywhere, and what it did is read by another model. Each part
#   is cleaned before it is cut (half a key is not found), and all of it once more at the end.
def digest(folder: Path, ask: dict) -> str:
    from harness.entries import signals
    from harness.host import deliverables
    from harness.record import redaction

    hide, cleaner = redaction.hiding(), redaction.Redactor(redaction.known_secrets())
    shaped = cleaner.text

    def clean(text: str) -> str:
        return shaped(hide(text))

    def cut(text, n: int) -> str:
        return _cut(clean(str(text or "")), n)

    folder, wf = Path(folder), _workflow(folder)
    nodes = {n["id"]: n for n in wf.get("nodes") or []}
    at, trail = str(ask["at"]), list(ask.get("trail") or [])
    route = str(ask.get("route") or "")
    left = replan.remaining(wf, ask.get("next") or "") if ask.get("next") in nodes else []
    if not left and at in nodes and not route:
        left = [i for i in replan.remaining(wf, replan.onward(wf, at)) if i != at]
    # Where it stops when nothing changes: an end the run is on its way to (a step that failed,
    # checks that did not pass), which the person's decision never follows.
    end = nodes.get(str(ask.get("next") or "")) or {}
    ends = end.get("type") == "end" and end.get("outcome") != "completed"
    # The last step has ended, and went on to Haskap's checks: the whole result is judged now.
    last = not left and not ends and not route and ask.get("type") not in (*WORKING, "budget")

    def name(i: str) -> str:
        n = nodes.get(i) or {}
        return f"{i}: {n.get('label') or n.get('title') or i}" + (
            f" ({n.get('entry') or n.get('agent')})" if n.get("entry") or n.get("agent") else "")

    # How long a step still to run should take, and whether that is worth splitting.
    def to_come(i: str) -> str:
        got = step_time.of_node(nodes.get(i) or {}, folder.parent, folder.name)
        return name(i) + (f" [{step_time.words(got['seconds'])}"
                          + (", long" if got["seconds"] >= step_time.LONG_MINUTES * 60 else "")
                          + "]" if got else "")

    out = ["The steps that ran: " + "; ".join(
        name(i) + (f" x{trail.count(i)}" if trail.count(i) > 1 else "")
        for i in dict.fromkeys(trail) if (nodes.get(i) or {}).get("type") in replan.WORK),
        ("If it goes on now, the run ends here, not completed"
         + (f" ({end.get('detail')})" if end.get("detail") else "")
         + ": no step, check or decision of the person's follows. Only a change goes on with it. "
         "Steps this leaves out: " + ("; ".join(name(i) for i in left) or "none") + ".") if ends else
        "The steps still to run, in order: " + ("; ".join(to_come(i) for i in left) or "none")
        + (". Then the routes are brought together." if route else
           ". Then Haskap's checks and the person's decision.")]
    if route:
        others = [r.get("title") or r["id"] for r in (nodes.get((ask.get("path") or [""])[0]) or {}).get("routes") or ()
                  if r["id"] != ask["path"][1]]
        out.append(f"This is the route \"{route}\", which runs at the same time as: {', '.join(others)}. "
                   "Judge its own part alone: the others work on copies of their own, and what they "
                   "make is not here. You may change this route's own steps; the others go on meanwhile.")
    said = {"quiet": f"The step {name(at)} is still working and has given no sign of life for "
                     f"{int(float(ask.get('quiet') or 0) // 60)} minutes.",
            "member": f"The step {name(at)} leads a team and is still working. {ask.get('member')}, a "
                      f"member of its team, just {'finished' if ask.get('how') == 'completed' else 'ended without finishing'}"
                      + (f" ({ask['detail']})" if ask.get("detail") else "")
                      + ". It was asked to: " + cut(ask.get("task"), 1500) + "\nIt changed: "
                      + (", ".join(ask.get("files") or ()) or "no file") + ". Its leader decides whether "
                      "to bring that in or have it done again; it gets your note at once. Is this what "
                      "the goal needs, and does the leader hand out the right work?",
            "busy": f"The step {name(at)} is still working after {int(ask.get('requests') or 0)} "
                    "model requests or commands. Does it get anywhere, or does it go round in circles (the same "
                    "commands again, work that is done already, an answer refused again and again)?",
            "long": f"The step {name(at)} is still working after "
                    f"{step_time.words(float(ask.get('seconds') or 0))}, and was expected to take "
                    f"{step_time.words(float(ask.get('expected') or 0))}. Is it nearly there, or does it do "
                    "more than it was asked? A note can tell it what to finish now and what to leave out.",
            "budget": "The run is paused at its spending limit: " + str(ask.get("detail") or "")
            }.get(ask.get("type")) or (f"What just ended: {name(at)}. It ended "
                                       f"{ask.get('status')}, outcome {ask.get('outcome')}.")
    out.append(said + ("" if ask.get("type") in (*WORKING, "budget") else _took(folder, nodes.get(at) or {})))
    if last:
        out.append("That was the last step: what the whole run made is below. Hold it to the goal "
                   "and to each part of \"Done when\" (After the last step).")
    if ask.get("type") not in (*WORKING, "budget") and ask.get("detail"):
        out.append("Its own words:\n" + cut(ask["detail"], 2500))
    with contextlib.suppress(Exception):
        groups = deliverables.of_run(folder)["groups"]
        # (The step that just ended first, then, after the last one, what each earlier step made.)
        own = set(ask.get("nodes") or (at,))
        for g in sorted(groups, key=lambda g: g.get("node") not in own):
            mine = g.get("node") in own
            if not mine and not (last and g.get("node") in trail):
                continue
            who = "It" if mine else f"Earlier, {name(str(g.get('node')))}"
            if g.get("said") and mine:
                out.append("What it said it did:\n" + cut(g["said"], 1500))
            for d in g["deliverables"]:
                for x in ([] if d["name"] == "Code change" else d["items"][:4]):
                    p = folder / str(x.get("path") or "")
                    made = f"{who} made {x.get('name')} ({d.get('kind_name') or d.get('kind')})"
                    if not p.is_file() or p.stat().st_size > 2_000_000:
                        out.append(made)
                        continue
                    text = p.read_bytes().decode("utf-8", "replace")
                    most = DATA_CHARS if d.get("kind") == "data" else (
                        TEXT_CHARS if mine else EARLIER_CHARS)
                    out.append(made + ("" if "\x00" in text[:2000] else
                                       ":\n<<<\n" + cut(text, most) + "\n>>>"))
                    gave = _answers(text, clean) if mine and d.get("kind") == "data" else ""
                    if gave:
                        out.append("What its last commands gave, the latest last:\n<<<\n" + gave + "\n>>>")
    with contextlib.suppress(Exception):
        c = {"files": deliverables.parse_patch(ask["patch"])} if ask.get("patch") is not None \
            else deliverables.change_of(folder, now=True)
        files = [f for f in c["files"] if not f.get("binary")]
        # (Said by name: what is not shown must not look as if it were not there.)
        unseen = [f"  {f['path']}" for f in c["files"] if f.get("binary")] + [
            f"  {x['path']} ({_LEFT_OUT.get(x['why'], x['why'])})" for x in c.get("left_out") or ()]
        if unseen:
            out.append("Changed too, but not shown here:\n" + "\n".join(unseen[:40])
                       + (f"\n  and {len(unseen) - 40 + (c.get('left_more') or 0)} more" if len(unseen) > 40 else ""))
        if c.get("copied_base"):
            out.append("The project no longer holds the commit the run began from: the change below is told from the one in "
                       "the run's own copy, which its agents can change.")
        if files:
            out.append(("What this route changed so far:\n" if route else
                        "The change to the project so far:\n") + "\n".join(
                f"  {f['path']} +{f['added']} -{f['removed']}" for f in files[:40])
                + (f"\n  and {len(files) - 40} more files" if len(files) > 40 else "")
                + ("\n  (and more than Haskap reads of a change)" if c.get("truncated") else ""))
            # (A line: [kind, its number before, its number now, its text]. A file's lines are cleaned together: most of a
            # private key's do not say what they are.)
            lines = [f"{f['path']}\n" + "\n".join(
                {"add": "+", "del": "-"}.get(x[0], " ") + str(x[3])[:LINE_CHARS]
                for h in cleaner.free_text({"hunks": redaction.hidden_in(f["hunks"], hide)})["hunks"] for x in h["lines"])
                for f in files[:12]]
            shown = "\n".join(lines).split("\n")
            more = len(shown) - DIFF_LINES
            out.append("<<<\n" + cut("\n".join(shown[:DIFF_LINES]), DIFF_CHARS)
                       + (f"\n[... {more:,} more lines]" if more > 0 else "") + "\n>>>")
    with contextlib.suppress(Exception):
        did = signals.did(folder, ask.get("nodes") or (at,), 15)
        if did:
            out.append("Its last commands:\n" + "\n".join(
                f"  {cut(e.get('text'), 200)}" + ("" if e.get("allowed", True) else " [refused]")
                for e in did))
    was = [r for r in live_driving.rows(folder) if r.get("kind") in ("note", "plan")]
    if was:
        out.append("What you decided earlier in this run:\n" + "\n".join(
            f"  after {r.get('at')}: {r.get('words')}" for r in was[-DECIDED:]))
    # (What is told first, what ran and how it ended, is never what is cut.)
    return cut("\n\n".join(out), DIGEST_CHARS)


# ----------------------------------------------------------------- what it decides

class _Refused(ValueError):
    pass


# Returns: Whether a step on catalog entry ``entry_id`` is asked about in every mode: it can act in
#   the real world (harness.runtime.approval_settings.ALWAYS_ASK_TIERS), or its use is confirmed by
#   the person each time.
def asks_always(entry_id: str) -> bool:
    from harness.entries import registry
    from harness.runtime import approval_settings

    e = registry.get(entry_id)
    return e is None or e.manifest.risk.tier in approval_settings.ALWAYS_ASK_TIERS \
        or bool(e.manifest.risk.confirm)


# Returns: What the model asked for as changes harness.host.replan takes, each with "name" (the
#   step's, for the person); and whether one is asked about in every mode.
# Errors: _Refused, in words the model can act on.
def _changes(conv, folder: Path, ask: dict, asked) -> tuple[list[dict], bool]:
    from harness.haskap_agents import planner
    from harness.ui import plan_runs, run_changes

    wf, out, careful = _workflow(folder), [], False
    nodes = {n["id"]: n for n in wf.get("nodes") or []}
    trail = list(ask.get("trail") or [])
    with conv.mu:
        doc = dict(conv.doc)
    shared = any(n.get("workspace") == "shared" for n in wf.get("nodes") or [])

    # Returns: (the workflow node of a step put in, asked for as ``c`` ({"entry", "entry_point",
    #   "does", "title", "minutes"}), whether it is asked about in every mode). Errors: _Refused.
    def made(c: dict) -> tuple[dict, bool]:
        steps, why = catalog_view.check_plan([{
            "entry": c.get("entry"), "entry_point": c.get("entry_point") or "",
            "does": c.get("does") or "", "title": c.get("title") or "",
            **({"minutes": c["minutes"]} if c.get("minutes") else {}), "uses": []}],
            conv.connection_kind())
        why = why + planner.licence_problems(doc, steps) + planner.install_problems(doc, steps)
        for s in steps:
            need = plan_runs.accounts_missing([s["entry"]])
            if need:
                why.append(f"{s['entry']} needs an account the person has not connected")
        if why:
            raise _Refused("; ".join(map(str, why)) + ". Name an entry that is ready, or do without")
        node = planner.plan_to_workflow(doc.get("task") or {}, steps, shared=shared)["nodes"][0]
        # (One that opens an app of the person's is asked about in every mode, like a dual-use entry.)
        return node, asks_always(steps[0]["entry"]) or bool(node.get("target"))

    for c in asked if isinstance(asked, list) else []:
        c = c if isinstance(c, dict) else {}
        kind, nid = str(c.get("kind") or ""), str(c.get("step") or "").strip()
        name = str((nodes.get(nid) or {}).get("title") or (nodes.get(nid) or {}).get("label") or nid)
        if kind == "redo":
            nid = nid or str(ask["at"])
            if trail.count(nid) >= REDOES:
                raise _Refused(f"{nid} has run {trail.count(nid)} times: find another way, or stop")
            name = str((nodes.get(nid) or {}).get("title") or (nodes.get(nid) or {}).get("label") or nid)
            out.append({"kind": kind, "step": nid, "note": str(c.get("note") or "").strip()[:1500],
                        "name": name})
        elif kind == "drop":
            out.append({"kind": kind, "step": nid, "name": name})
        elif kind == "change":
            model = str(c.get("model") or "").strip()
            why = run_changes.model_refusal(model) if model else ""
            if why:
                raise _Refused(str(why))
            out.append({"kind": kind, "step": nid, "does": str(c.get("does") or "").strip()[:600],
                        "model": model, "name": name})
        elif kind == "add":
            node, risky = made(c)
            careful = careful or risky
            node["id"] = f"add-{node.get('entry') or node.get('agent')}"[:44]
            opens = f" ({node['target']})" if node.get("target") else ""
            out.append({"kind": kind, "after": str(c.get("after") or ""), "node": node,
                        "name": str(c.get("title") or c.get("does") or node.get("entry"))[:120] + opens})
        elif kind == "split":
            routes = []
            for r in c.get("routes") if isinstance(c.get("routes"), list) else []:
                r = r if isinstance(r, dict) else {}
                got = [made(x if isinstance(x, dict) else {}) for x in r.get("steps") or []]
                careful = careful or any(risky for _node, risky in got)
                routes.append({"title": " ".join(str(r.get("title") or "").split())[:80],
                               "nodes": [node for node, _risky in got]})
            if any(not r["title"] for r in routes):
                raise _Refused("give each route a short name")
            out.append({"kind": kind, "step": nid, "name": name, "routes": routes})
        else:
            raise _Refused(f"{kind!r} is not a kind of change; one of: {', '.join(replan.KINDS)}")
    try:
        replan.replan(wf, at=str(ask["at"]), nxt=str(ask.get("next") or ""), trail=trail, changes=out,
                      path=ask.get("path") or ())
    except replan.ReplanError as exc:
        raise _Refused(str(exc)) from None
    return out, careful


# Haskap's look at ``ask`` in run ``folder`` of conversation ``conv``: one short session.
# Returns: {"verdict", "why", "note", "changes", "careful"}; {"verdict": "go_on", "failed": why} when
#   it could not look.
def look(conv, folder: Path, ask: dict, *, opener=None, stop=lambda: False) -> dict:
    from harness.entries import support
    from harness.haskap_agents import ledger

    got: dict = {}
    only = {**dict.fromkeys(WORKING, ("go_on", "note", "stop")), "budget": ("go_on", "stop")}.get(
        str(ask.get("type")), VERDICTS)

    def decide(a: dict) -> tuple[str, bool]:
        verdict, why = str(a.get("verdict") or ""), " ".join(str(a.get("why") or "").split())[:300]
        if verdict not in only:
            return f"Here a verdict is one of: {', '.join(only)}.", True
        if not why:
            return "Say why, in one short sentence for the person.", True
        note = str(a.get("note") or "").strip()[:1200]
        if verdict == "note" and not note:
            return "Say the note.", True
        changes, careful = [], False
        if verdict == "change":
            try:
                changes, careful = _changes(conv, folder, ask, a.get("changes"))
            except _Refused as exc:
                return f"Not taken: {exc}.", True
        got.clear()
        got.update(verdict=verdict, why=why, note=note, changes=changes, careful=careful)
        return "Taken. End your turn now.", False

    with conv.mu:
        connection = str(conv.doc.get("connection") or "")
    kind = support.connection_of(hosting.split(connection)[0])
    server = session = None
    try:
        server = tools.Server([*tools.catalog_tools(kind), tools.search_tool(), tools.Spec(
            "decide", "Decide what happens next in the run. Call it once.", DECIDE_SCHEMA, decide)])
        session = hosting.open_session(connection, skill("driving.md"), server.path, opener,
                                       place=conv.place(), limit=conv.spend_allowance(),
                                       agent="driving")
        means = {**dict.fromkeys(WORKING, "Here `go_on` lets it work on, `note` is given to it now, "
                                          "and `stop` " + (
                     "holds it where it is until the person lets it go on: say so." if alone()
                     else "asks the person.")),
                 "budget": "Here `go_on` means what is left is worth a higher limit, and `stop` "
                           "leaves the run paused for the person."}.get(str(ask.get("type")), "")
        text = "\n\n".join(x for x in (ledger.text(conv.id, root=conv.root), digest(folder, ask),
                                       means, "Decide now.") if x)
        # (One that ends its turn in words alone is asked once more.)
        for said in (text, "You have not decided yet: call `decide` now, once."):
            r = session.turn(text=said, images=[], output_schema=None, timeout=LOOK_SECONDS,
                             cancelled=stop, on_text=None, effort=None)
            if got or stop() or not isinstance(r, dict) or r.get("status") != "completed":
                break
    except Exception as exc:  # noqa: BLE001 - a look that fails never holds the run
        r = {"failure": {"detail": f"{type(exc).__name__}: {exc}"}}
    finally:
        for x in (server, session):
            if x is not None:
                with contextlib.suppress(Exception):
                    x.close()
    if got:
        return got
    fail = (r or {}).get("failure") if isinstance(r, dict) else None
    why = (fail.get("detail") if isinstance(fail, dict) else fail) or "it decided nothing"
    return {"verdict": "go_on", "why": "", "note": "", "changes": [], "careful": False,
            "failed": str(why)[:300]}


# ----------------------------------------------------------------- what it does

# Returns: What Haskap is told of driving a run when it plans one ("" while the Experiments are off).
def guide() -> str:
    return ("\n\n--- The run is driven live ---\n"
            "You look at what came of each step before the next one starts, and may leave a note, or "
            "change what is left of the plan (in Full auto by yourself, else the person is asked). So "
            "plan a good first guess, not every eventuality: make the first steps firm, say in each "
            "step's `does` what it must achieve rather than how, and mark a later step that hangs on "
            "what earlier ones find with `expected: true`. The goal, `done_when` and "
            "`kill_criteria` are what the steps are judged by, and after the last step all the run "
            "made is held to each part of `done_when`: so make them things that can be seen.\n")


# Returns: Whether the approval mode lets Haskap change a run by itself.
def alone() -> bool:
    from harness.runtime import approval_settings

    return approval_settings.current().get("mode") == "full_auto"


# Returns: How many changes to run ``folder``'s plan were made, and how many it may make.
def _count(folder: Path) -> tuple[int, int]:
    from harness.ui import run_changes

    made = sum(1 for p in run_changes.proposals(folder)
               if p.get("kind") == "plan" and p.get("status") == "approved")
    more = sum(1 for r in live_driving.rows(folder) if r.get("kind") == "limit"
               and r.get("what") == "changes")
    return made, CHANGES * (1 + more)


# Says ``why`` in the run's conversation as Haskap's own message, with its card (proposal ``pid``,
#   when it has one). Returns: whether it was said (False: a turn is writing the conversation).
def _say(cid: str, root, run_id: str, why: str, pid: str) -> bool:
    from harness.haskap_agents import groupchat

    def add(c) -> None:
        c.add("planner", why, **({"proposals": [{"run_id": run_id, "id": pid}]} if pid else {}))

    return groupchat._edit(cid, root, add, wait=0.2)


# Tells the person that run ``run_id`` of ``conv`` waits for them, ``why``.
def _notify(conv, why: str, pid: str) -> None:
    from harness.haskap_agents import groupchat

    groupchat._needs_you(conv, "Haskap", why, pid)


class Driver:
    """Watches the runs this window started and looks at each step they wait at, on threads of its
    own (one a run at a time), until stopped."""

    # ``state``: the UI's; ``opener``: a session opener (tests).
    def __init__(self, state, opener=None) -> None:
        self.state, self.opener = state, opener
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # The runs being looked at, and each step of a route being looked at (run, its number).
        self._busy: set[str | tuple[str, int]] = set()
        self._changing: dict[str, threading.Lock] = {}
        self._mu = threading.Lock()
        self._quiet_at: dict[str, float] = {}
        self._quiet_seen: set[tuple] = set()
        self._raised: dict[str, float] = {}
        # What Haskap has to say in a chat, until it is said ({key: (conversation, its root, run,
        # words, proposal id)}): a chat in the middle of a long turn is written to only once it ends.
        self._unsaid: dict[str, tuple] = {}
        self._looked_back = False

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="haskap-driving", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception:  # noqa: BLE001 - the next pass tries again
                _log.exception("driving: a pass failed")

    # One pass over the driven runs. Returns: The runs a look was started for.
    def tick(self, *, wait: bool = False) -> list[str]:
        from harness.ui import host_runs

        if not self._looked_back:
            self._looked_back = True
            self._left_unsaid()
        for key, said in list(self._unsaid.items()):
            if _say(*said):
                self._unsaid.pop(key, None)
        out = []
        for run_id in host_runs.driven(self.state):
            folder = host_runs.run_dir(self.state, run_id)
            if folder is None:
                continue
            # (Steps of routes end side by side, and none waits for the look at another.)
            while (ask := live_driving.waiting(folder)) is not None:
                if live_driving.claim(folder, ask["n"]):
                    out.append(run_id)
                    self._start((run_id, ask["n"]) if ask.get("route") else run_id, run_id, folder,
                                ask, wait)
            with self._mu:
                if run_id in self._busy:
                    continue
            ask = self._quiet(run_id, folder) or self._at_limit(run_id, folder)
            if ask is not None:
                out.append(run_id)
                self._start(run_id, run_id, folder, ask, wait)
        return out

    # Looks at ``ask`` in run ``run_id`` on a thread of its own (``wait``: here), ``key`` busy meanwhile.
    def _start(self, key, run_id: str, folder: Path, ask: dict, wait: bool) -> None:
        def work() -> None:
            try:
                self._one(run_id, folder, ask)
            finally:
                with self._mu:
                    self._busy.discard(key)

        with self._mu:
            self._busy.add(key)
        if wait:
            work()
        else:
            threading.Thread(target=work, daemon=True, name=f"driving-{run_id}").start()

    # Finds what was asked in a run's plan change and never said in its chat (Haskap ended first), so
    #   it is said now: without it, the run waits with nothing to answer.
    def _left_unsaid(self) -> None:
        from harness.ui import host_runs, run_changes

        for folder in live_driving.stopped_for_a_change(host_runs.root_of(self.state)):
            with contextlib.suppress(Exception):
                conv = self._conv(folder.name)
                if conv is None:
                    continue
                have = {p.get("id") for m in conv.doc.get("messages") or []
                        for p in m.get("proposals") or []}
                for p in run_changes.proposals(folder):
                    if p.get("kind") in run_changes.DRIVING and p.get("status") == "open" \
                            and p["id"] not in have:
                        self._unsaid[p["id"]] = (conv.id, conv.root, folder.name,
                                                 str(p.get("why") or ""), p["id"])

    # Returns: The ask for a step of run ``folder`` whose team has a member that ended, or that has gone
    #   quiet (once a visit), has taken far longer than expected (once a visit: step_time.OVER) or
    #   goes on and on (BUSY_REQUESTS, then each time that has doubled), or None. Steps working beside
    #   each other are looked at one after another.
    def _quiet(self, run_id: str, folder: Path) -> dict | None:
        from harness.entries import signals

        now = time.monotonic()
        if now - self._quiet_at.get(run_id, 0.0) < QUIET_EVERY:
            return None
        self._quiet_at[run_id] = now
        steps, how = signals.going(folder)
        working = [k for k, s in steps.items() if s["state"] == "working"]
        return self._member(run_id, folder, working) or next(
            (ask for at in working if (ask := self._going(run_id, folder, how.get(at), at, working))), None)

    # Returns: The ask for the member of a team that ended last and was not looked at, while its leader
    #   (one of the steps ``working``) goes on; or None.
    def _member(self, run_id: str, folder: Path, working: list[str]) -> dict | None:
        from harness.record.jsonl import run_steps

        wf = _workflow(folder)
        leads = {n["id"]: n for n in wf.get("nodes") or [] if n.get("team") and n["id"] in working}
        if not leads:
            return None
        rows = [r for r in run_steps(folder) if r.get("event") == "host_route" and r.get("node") in leads]
        for k, r in reversed(list(enumerate(rows))):
            if r.get("status") not in ("completed", "failed"):
                continue
            key = (run_id, r["node"], k, "member")
            if key in self._quiet_seen or time.time() - (step_time.epoch(r.get("ts")) or 0) > MEMBER_SECONDS:
                return None
            # (Those that ended before it are this look's as well: what counts is where the team is.)
            self._quiet_seen.update((run_id, x["node"], i, "member") for i, x in enumerate(rows[:k + 1]))
            asked = next((x for x in reversed(rows[:k]) if x.get("status") == "started"
                          and x.get("route") == r["route"]), {})
            start = next((m["start"] for m in leads[r["node"]]["team"] if m["id"] == r["route"]), "")
            return {"at": r["node"], "next": "", "type": "member", "how": r["status"], "trail": [],
                    "member": str(r.get("title") or r["route"]), "detail": str(r.get("detail") or ""),
                    "task": str(asked.get("detail") or ""), "files": list(r.get("files") or ())[:40],
                    "nodes": replan.remaining(wf, start)}
        return None

    # Returns: The ask for step ``at`` (one of those ``working``) by how it goes (``how``: signals.going's of it, None
    #   while it did nothing), or None.
    def _going(self, run_id: str, folder: Path, how: dict | None, at: str, working: list[str]) -> dict | None:
        from harness.entries import steering
        from harness.record.jsonl import run_steps

        if how is None or steering.held(folder, at):
            return None
        wf = hw.with_attempts(_workflow(folder))
        node = next((n for n in wf.get("nodes") or [] if n.get("id") == at), {})
        if any(i in working for m in node.get("team") or () for i in replan.remaining(wf, m["start"])):
            return None          # (it waits for its team, whose steps are looked at)
        began = how["began"]

        # Returns: The ask for it, with the steps that ended before now, in order, each as often as it ran.
        def ask(**why) -> dict:
            return {"at": at, "next": "", "trail": [str(r.get("node")) for r in run_steps(folder)
                                                    if r.get("event") == "host_step"], **why}

        quiet = time.time() - how["last"]
        if quiet >= QUIET_SECONDS and (run_id, at, began) not in self._quiet_seen:
            self._quiet_seen.add((run_id, at, began))
            return ask(type="quiet", quiet=quiet)
        due = step_time.of_node(node, Path(folder).parent, run_id) if node else None
        took = time.time() - how["since"]
        if due and (run_id, at, began, "long") not in self._quiet_seen and took >= max(
                due["seconds"] * step_time.OVER, due["seconds"] + step_time.OVER_SECONDS):
            self._quiet_seen.add((run_id, at, began, "long"))
            return ask(type="long", seconds=took, expected=due["seconds"])
        times = (how["asked"] // BUSY_REQUESTS).bit_length()
        if quiet >= QUIET_SECONDS or not times or (run_id, at, began, times) in self._quiet_seen:
            return None
        self._quiet_seen.add((run_id, at, began, times))
        return ask(type="busy", requests=how["asked"])

    # Returns: The ask for a run paused at its spending limit, in Full auto alone (else its card
    #   asks the person), and only when it spent something since its limit was last raised; or None.
    def _at_limit(self, run_id: str, folder: Path) -> dict | None:
        from harness.host import runs

        d = runs.describe(folder) or {}
        st = d.get("status") or {}
        if d.get("state") != "paused" or st.get("reason") != "budget" or not alone():
            return None
        spent = _spent(folder)
        if spent <= self._raised.get(run_id, -1.0):
            return None
        self._raised[run_id] = spent
        return {"at": str(st.get("node") or ""), "type": "budget", "next": str(st.get("node") or ""),
                "detail": str(st.get("detail") or ""), "trail": list(st.get("trail") or [])}

    # Looks at ``ask`` in run ``run_id`` and does what was decided.
    def _one(self, run_id: str, folder: Path, ask: dict) -> None:
        go = "on"
        try:
            conv = self._conv(run_id)
            if conv is None:
                return
            got = look(conv, folder, ask, opener=self.opener, stop=self._stop.is_set)
            go = self._do(conv, run_id, folder, ask, got)
        except Exception:  # noqa: BLE001 - whatever failed, the run is let go on
            _log.exception("driving: a look at %s failed", run_id)
        finally:
            if go == "on" and ask.get("n") is not None:
                live_driving.answer(folder, ask["n"], "on")

    def _conv(self, run_id: str):
        from harness.haskap_agents import groupchat
        from harness.ui import host_runs

        plan = host_runs.plan_of(self.state, run_id)
        return groupchat._load_conv(groupchat.Planner, plan["conversation"], None) if plan else None

    # Returns: "on" when the run goes on as it is, "pause" when it stops for its plan to change (its
    #   answer given here), "change" when a route's own plan is or may be changed, the others at work.
    def _do(self, conv, run_id: str, folder: Path, ask: dict, got: dict) -> str:
        from harness.entries import steering

        at, verdict, why = str(ask["at"]), got["verdict"], got["why"]
        row = {"at": at, "words": why}
        if got.get("failed"):
            live_driving.log(folder, {**row, "kind": "late", "why": got["failed"]})
            return "on"
        if ask.get("type") == "budget":
            return self._limit(run_id, folder, ask, got)
        if verdict == "go_on":
            live_driving.log(folder, {**row, "kind": "on"})
            return "on"
        if verdict == "note":
            to = at if ask.get("type") in WORKING else str(ask.get("next") or "")
            wf = hw.with_attempts(_workflow(folder))
            if not any(n["id"] == to and n["type"] in replan.WORK for n in wf.get("nodes") or []):
                live_driving.log(folder, {**row, "kind": "on"})
                return "on"
            steering.post(folder, got["note"], by="haskap", step=to)
            live_driving.log(folder, {**row, "kind": "note", "to": to, "note": got["note"]})
            return "on"
        if ask.get("type") in WORKING:
            if alone():
                steering.hold(folder, at, True, by="haskap", why=why)
            self._tell(f"{run_id}:{at}:{ask['type']}", conv, run_id, why)
            _notify(conv, why, f"{run_id}:{at}:{ask['type']}")
            live_driving.log(folder, {**row, "kind": "stop"})
            return "on"
        with self._mu:
            one = self._changing.setdefault(run_id, threading.Lock())
        # (One change to a run's plan at a time: routes side by side may each have one.)
        with one:
            return self._change(conv, run_id, folder, ask, got, row)

    # Makes the change to run ``run_id``'s plan that was decided, or stops it: at once in Full auto,
    #   else once the person has said so. A route's own plan is changed while the others go on.
    # Returns: As _do.
    def _change(self, conv, run_id: str, folder: Path, ask: dict, got: dict, row: dict) -> str:
        from harness.ui import host_runs, run_changes

        at, verdict, why = str(ask["at"]), got["verdict"], got["why"]
        made, most = _count(folder)
        auto = alone() and not got.get("careful")
        if verdict == "change" and made >= most and auto:
            live_driving.log(folder, {"at": at, "kind": "limit", "what": "changes",
                                      "to": most + CHANGES, "words": ""})
        rec = run_changes.propose_plan(folder, ask, got["changes"], why, stop=verdict == "stop")
        live_driving.log(folder, {**row, "kind": "plan" if verdict == "change" else "stop",
                                  "id": rec["id"]})
        beside = bool(ask.get("route")) and verdict == "change"
        pid = host_runs.pid_of(folder)
        if beside:
            live_driving.held(folder, ask["n"])
        else:
            live_driving.answer(folder, ask["n"], "pause")
        self._tell(rec["id"], conv, run_id, why, rec["id"])
        if not auto:
            _notify(conv, why, rec["id"])
            return "change" if beside else "pause"
        # Full auto: it is applied once the run has stopped, and the run goes on; to a route's own
        # plan at once. (Routes beside one that stops the run end their steps first.)
        if not beside:
            self._stopped(folder, ROUTES_SECONDS if ask.get("route") else 60.0)
            host_runs.settled(run_id, pid=pid)
        code, out = host_runs.answer_proposal(self.state, run_id,
                                              {"id": rec["id"], "decision": "approve"}, by="haskap")
        if code != 200 or (out.get("proposal") or {}).get("status") != "approved":
            _log.warning("driving: %s was not changed: %s", run_id, out)
            if beside:
                return "on"
        return "change" if beside else "pause"

    # Says ``why`` in the run's chat now, or as soon as the chat is free (_unsaid).
    def _tell(self, key: str, conv, run_id: str, why: str, pid: str = "") -> None:
        said = (conv.id, conv.root, run_id, why, pid)
        if not _say(*said):
            self._unsaid[key] = said

    # Waits (briefly) until run ``folder`` is not running, so its plan can change.
    def _stopped(self, folder: Path, seconds: float = 60.0) -> None:
        from harness.host import runs

        end = time.monotonic() + seconds
        while time.monotonic() < end and (runs.describe(folder) or {}).get("state") == "running":
            time.sleep(0.1)

    # A run at its spending limit in Full auto: raised, when Haskap finds the rest worth it, to what
    #   the run's estimate says the rest costs (harness.ui.run_finish.budget_of); else it stays
    #   paused, and its card asks the person.
    def _limit(self, run_id: str, folder: Path, ask: dict, got: dict) -> str:
        from harness.ui import host_runs

        code, v = host_runs.view(self.state, run_id)
        to = (v.get("budget") or {}).get("raise_to") if code == 200 else None
        if got["verdict"] != "go_on" or not to:
            live_driving.log(folder, {"at": ask["at"], "kind": "stop", "words": got["why"]})
            return "pause"
        host_runs.settled(run_id)
        code, _out = host_runs.resume(self.state, run_id, {"max_usd": to})
        if code == 202:
            live_driving.log(folder, {"at": ask["at"], "kind": "limit", "what": "spending",
                                      "to": to, "words": got["why"]})
        return "pause"


# Returns: What run ``folder`` has spent, in US dollars (its ledger as it was last written).
def _spent(folder: Path) -> float:
    from harness.host import run_files

    got = run_files.read_json(Path(folder) / run_files.HOST_DIR / "ledger.json")
    usd = got.get("usd") if isinstance(got, dict) else None
    return float(usd) if isinstance(usd, int | float) else 0.0


__all__ = ("CHANGES", "DECIDE_SCHEMA", "Driver", "alone", "asks_always", "digest", "guide", "look")
