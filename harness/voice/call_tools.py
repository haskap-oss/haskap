# harness/voice/call_tools.py
# Purpose: What a member of a voice call may do beyond talking, as MCP tools beside its own (the same tools, checks and limits as in typed chat): show something on the call's stage, ask the person to approve an action only the person takes in chat, invite another member; and the line it is told while a call is on.
# Used by: harness.haskap_agents.planner (Planner.specs and turn_note, while its conversation
#   has a call), harness.haskap_agents.groupchat (a guest's turn on a call), tests/voice/.
#
# Nothing here loosens a control: sharing only shows what the conversation already holds (its
# plan, one of its runs and that run's change, a file of the Library); starting the plan's run,
# pausing a run and removing a member are never done by a member: each becomes a request the
# person answers on the call (Approve or Not now), and Approve takes the route typed chat takes
# (harness.voice.call.Call.decide: harness.ui.plan_runs.start, harness.ui.host_runs.pause), under
# the same approval mode and checks. Inviting is what Haskap's invite_guest already does in chat.

from __future__ import annotations

from harness.haskap_agents.tools import Spec, _obj

_STR = {"type": "string"}
# The Library pictures the stage shows (their content type), by their checked type (never SVG:
#   a picture with scripts in it).
IMAGES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}

SHARE_SCHEMA = _obj({
    "what": {"type": "string", "enum": ["plan", "options", "run", "change", "file"],
             "description": "plan: the proposed plan with its graph; options: the plan's "
             "alternatives side by side; run: a run's progress; change: a run's change (its "
             "diff); file: a file of the Library (a picture is shown)"},
    "run_id": {**_STR, "description": "run and change: which run of this conversation "
               "(default: the latest)"},
    "file": {**_STR, "description": "file: the Library file's name"},
    "point_at": {**_STR, "description": "plan: the step to point at (its entry or number)"}},
    ["what"])
ASK_SCHEMA = _obj({
    "action": {"type": "string", "enum": ["start_run", "pause_run", "remove_member"]},
    "run_id": {**_STR, "description": "pause_run: which run (default: the latest)"},
    "member": {**_STR, "description": "remove_member: the guest's name"},
    "why": {**_STR, "description": "One short sentence the person reads"}}, ["action"])
INVITE_SCHEMA = _obj({
    "guest": {**_STR, "description": "The guest's name, such as Reviewer"},
    "why": {**_STR, "description": "What it should look at"}}, ["guest"])


# Returns: The note a member's turn starts with while a call is on ("" when none): talk in a few
#   short spoken sentences, and how to show or ask for things.
def note(cid: str, name: str = "Haskap") -> str:
    from harness.voice import call

    c = call.get(cid)
    if c is None:
        return ""
    others = [m.name for m in c.members if m.kind != "person" and m.name != name]
    return (f"[Voice call] You are {name}, speaking on a voice call with the person"
            + (f" and {', '.join(others)}" if others else "") + ". What you write is said "
            "aloud: answer in two to four short spoken sentences, in plain words, with no lists, "
            "tables, code or links. To show something, use share_on_stage. To start or pause a "
            "run, or to remove someone from the call, use ask_person: the person approves it; "
            "never say it is done before they do.\n\n")


# Returns: [(n, step)] of the conversation's plan.
def _steps(doc: dict) -> list[dict]:
    return [{"n": i + 1, "entry": str(s.get("entry") or ""), "does": str(s.get("does") or "")}
            for i, s in enumerate(doc.get("plan") or []) if isinstance(s, dict)]


# Returns: The run of the conversation named run_id ("" the latest), or None.
def _run(doc: dict, run_id: str) -> dict | None:
    runs = [r for r in doc.get("runs") or [] if isinstance(r, dict) and r.get("run_id")]
    if not run_id:
        return runs[-1] if runs else None
    return next((r for r in runs if r["run_id"] == run_id), None)


# Returns: The Library file named name (or its id), from the call's UI state, or None.
def library_file(state, name: str) -> dict | None:
    from pathlib import Path

    from harness.record import library

    if state is None or not name:
        return None
    roots = [Path(d) for _kind, d in getattr(state, "roots", [])]
    rows = library.index(roots, state.tickets_root)
    low = name.strip().lower()
    return next((r for r in rows if r["id"] == name or r["name"].lower() == low), None) or \
        next((r for r in rows if low and low in r["name"].lower()), None)


# Returns: The call's tools for a member of conversation conv (its turn's conversation) named
#   name (its id member: "haskap" by default); [] when no call is on. Haskap invites with its
#   own invite_guest; a guest gets invite_member. Haskap's shares go on the stage; a guest's
#   raise its hand first (harness.voice.call.Call.offer).
def specs(conv, name: str = "Haskap", guest: bool = False, member: str = "") -> list[Spec]:
    from harness.voice import call

    if call.get(conv.id) is None:
        return []

    def live():
        c = call.get(conv.id)
        if c is None:
            raise LookupError("The call has ended; nothing was shown or asked.")
        return c

    def share(a: dict) -> tuple[str, bool]:
        try:
            c = live()
        except LookupError as exc:
            return str(exc), True
        what = str(a.get("what") or "")
        doc = conv.doc
        if what in ("plan", "options"):
            if not doc.get("task"):
                return "There is no plan yet to show.", True
            if what == "options" and not doc.get("alternatives"):
                return "The plan has no alternatives to compare.", True
            item = {"kind": what, "title": "the plan" if what == "plan" else "the options",
                    "task": str((doc["task"] or {}).get("title") or ""),
                    "version": int((doc["task"] or {}).get("version") or 0),
                    "steps": _steps(doc), "point": str(a.get("point_at") or "")[:80]}
        elif what in ("run", "change"):
            r = _run(doc, str(a.get("run_id") or ""))
            if r is None:
                return "This conversation has no such run.", True
            item = {"kind": what, "run_id": r["run_id"],
                    "title": "the run's progress" if what == "run" else "the run's change"}
        elif what == "file":
            f = library_file(c.state, str(a.get("file") or ""))
            if f is None:
                return f"There is no Library file named {a.get('file')!r}.", True
            item = {"kind": "file", "file": f["id"], "name": f["name"], "title": f["name"],
                    "label": str(f.get("label") or ""), "size": int(f.get("size") or 0),
                    "image": str(f.get("label") or "") in IMAGES}
        else:
            return "Share the plan, a run, a run's change or a Library file.", True
        try:
            got, _req = c.offer(item, member or ("haskap" if not guest else name.lower()), name,
                                conv=conv)
        except ValueError as exc:
            return str(exc), True
        return {"shown": f"It is on the stage for everyone on the call: {item['title']}.",
                "queued": f"Approved; {item['title']} goes on the stage when the share before "
                          "it ends.",
                "raised": f"Your hand is raised to show {item['title']}; the person decides.",
                "declined": "The person said not now; it is not shown."}.get(got, got), False

    def ask(a: dict) -> tuple[str, bool]:
        try:
            c = live()
        except LookupError as exc:
            return str(exc), True
        action = str(a.get("action") or "")
        doc = conv.doc
        run_id, member, version = "", "", 0
        if action == "start_run":
            if not doc.get("task") or not doc.get("plan"):
                return "There is no plan to run yet.", True
            version = int((doc["task"] or {}).get("version") or 0)
        elif action == "pause_run":
            r = _run(doc, str(a.get("run_id") or ""))
            if r is None:
                return "This conversation has no such run.", True
            run_id = r["run_id"]
        elif action == "remove_member":
            from harness.haskap_agents import groupchat

            g = groupchat.find(str(a.get("member") or ""))
            if g is None or c.member(g.id) is None:
                return f"{a.get('member')!r} is not on the call.", True
            member = g.id
        else:
            return "Ask to start_run, pause_run or remove_member.", True
        req = c.ask(action, name, conv, run_id=run_id, member=member,
                    why=str(a.get("why") or ""), task_version=version)
        return (f"Asked: {req['text']} The person answers on the call; it is not done until "
                "they approve it."), False

    out = [Spec("share_on_stage", "Show something on the call's stage for everyone on it, as "
                "the chat shows it: the proposed plan with its graph (pointing at a step), the "
                "plan's alternatives, a run's progress, a run's change, or a Library file. "
                "Showing does nothing else: a run still starts only when the person approves it."
                + (" A guest raises its hand first; it shows once approved." if guest else ""),
                SHARE_SCHEMA, share),
           Spec("ask_person", "Ask the person to approve starting the plan's run, pausing a "
                "run, or removing a member from the call. Only the person does these; they "
                "approve or decline on the call.", ASK_SCHEMA, ask)]
    if guest:
        def invite(a: dict) -> tuple[str, bool]:
            from harness.catalog import agent_trash
            from harness.haskap_agents import groupchat
            from harness.haskap_agents.conversation import _now

            g = groupchat.find(str(a.get("guest") or ""))
            if g is None or agent_trash.guest_removed(g.id):
                return (f"There is no guest {a.get('guest')!r}; guests: "
                        + ", ".join(x.name for x in agent_trash.guests()), True)
            with conv.mu:
                invites = conv.doc.setdefault("invites", [])
                if any(i["guest"] == g.id for i in invites):
                    return f"The {g.name} is invited already.", True
                invites.append({"guest": g.id, "name": g.name, "at": _now(),
                                "why": str(a.get("why") or "").strip()})
            conv.add("system", f"{name} invited {g.name}")
            return f"Invited; the {g.name} joins the call after your turn.", False

        out.append(Spec("invite_member", "Invite another guest to the call (such as the "
                        "Reviewer): it joins after your turn and speaks once.", INVITE_SCHEMA,
                        invite))
    return out
