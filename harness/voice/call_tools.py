# harness/voice/call_tools.py
# Purpose: What Haskap may do on a voice call beyond talking, as MCP tools beside its own (the same tools, checks and limits as in typed chat): present on the call's stage (show an item as the chat shows it, a slide deck, the blank board; draw on it by anchors; page it), and ask the person to approve an action only the person takes in chat; and the line each member is told while a call is on.
# Used by: harness.haskap_agents.planner (Planner.specs and turn_note, while its conversation
#   has a call), harness.haskap_agents.groupchat (a guest's note on a call), tests/voice/.
#
# Haskap is the stage's only presenter; guests have no tools on a call (they only speak, and ask
# Haskap out loud to show something). Its know-how is one skill file, skills/stage.md, given
# with its call note. Nothing here loosens a control: the stage only shows what the
# conversation already holds (its plan, one of its runs and that run's change, a Library file,
# a deck Haskap wrote), within Haskap's caps (harness.voice.stage.caps); starting the plan's
# run, pausing a run and removing a member are never done by Haskap: each becomes a request the
# person answers on the call (Approve or Not now), and Approve takes the route typed chat takes
# (harness.voice.call.Call.decide: harness.ui.plan_runs.start, harness.ui.host_runs.pause), under
# the same approval mode and checks.

from __future__ import annotations

from harness.haskap_agents.tools import Spec, _obj

_STR = {"type": "string"}
# The Library pictures the stage shows (their content type), by their checked type (never SVG:
#   a picture with scripts in it).
IMAGES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}

SHARE_SCHEMA = _obj({
    "what": {"type": "string",
             "enum": ["plan", "options", "run", "change", "file", "sources", "board",
                      "nothing"],
             "description": "plan: the proposed plan with its graph; options: the plan's "
             "alternatives; run: a run's progress; change: a run's change (its diff); file: a "
             "Library file (a picture is shown); sources: the Researcher's answer with its "
             "citations and sources (point at one with source:<n>); board: a blank board to "
             "draw on; nothing: stop showing"},
    "run_id": {**_STR, "description": "run and change: which run of this conversation "
               "(default: the latest)"},
    "answer": {**_STR, "description": "sources: which Sources card (its id; default: the "
               "latest)"},
    "file": {**_STR, "description": "file: the Library file's name"}}, ["what"])
DECK_SCHEMA = _obj({
    "markdown": {**_STR, "description": "The outline: '# Title', then up to about six short "
                 "slides, each starting '## heading' with a few short lines; a line 'Note: ...' "
                 "is the slide's speaker note; '[[embed plan]]' (or change, run) puts that item "
                 "in the slide as a simple diagram (the gist), '[[embed plan card]]' (or change "
                 "card, run card) as a picture of the real chat card (the detail), '[[embed plan "
                 "graph]]' as the plan's real graph"}}, ["markdown"])
INK_SCHEMA = _obj({
    "shape": {"type": "string", "enum": ["circle", "box", "underline", "arrow", "point",
                                         "label"]},
    "at": {**_STR, "description": "An anchor, never coordinates: node:<entry or number>, "
           "lines:<from>-<to> or lines:<file>:<from>-<to>, file:<path>, source:<n> (a source of "
           "the Sources card shown), region:<top | bottom | left | right | center | top-left | "
           "top-right | bottom-left | bottom-right | title>, slide:<n>"},
    "to": {**_STR, "description": "arrow: the anchor it points to"},
    "label": {**_STR, "description": "A few words written beside it"}}, ["shape", "at"])
PAGE_SCHEMA = _obj({"slide": {"type": "integer", "minimum": 1, "maximum": 40}}, ["slide"])
ASK_SCHEMA = _obj({
    "action": {"type": "string", "enum": ["start_run", "pause_run", "remove_member"]},
    "run_id": {**_STR, "description": "pause_run: which run (default: the latest)"},
    "member": {**_STR, "description": "remove_member: the guest's name"},
    "why": {**_STR, "description": "One short sentence the person reads"}}, ["action"])

# Returns: The note a member's turn starts with while a call is on ("" when none): talk in a few
#   short spoken sentences; Haskap also gets the stage skill (skills/stage.md), a guest the
#   words that it only speaks.
def note(cid: str, name: str = "Haskap") -> str:
    from harness.voice import call

    c = call.get(cid)
    if c is None:
        return ""
    others = [m.name for m in c.members if m.kind != "person" and m.name != name]
    head = (f"[Voice call] You are {name}, speaking on a voice call with the person"
            + (f" and {', '.join(others)}" if others else "") + ". What you write is said "
            "aloud: answer in two to four short spoken sentences, in plain words, with no lists, "
            "tables, code or links. ")
    if name != "Haskap":
        return head + ("You only speak: if something should be shown, ask Haskap out loud "
                       "(\"Haskap, can you bring up the diff?\").\n\n")
    from harness.haskap_agents.conversation import skill

    st = c.stage or {}
    shown = (f"Shown now: {st.get('title')}" + (f", slide {c.slide} of {st.get('slides')}"
                                                if st.get("kind") == "deck" else "")
             if st else "Shown now: nothing (the blank board).")
    return (head + "To start or pause a run, or to remove someone from the call, use "
            "ask_person: the person approves it; never say it is done before they do.\n"
            + shown + "\n\n" + skill("stage.md") + "\n\n")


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


# Returns: Haskap's call tools for its turn writing conversation conv; [] when no call is on.
def specs(conv) -> list[Spec]:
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
        if what == "nothing":
            c.share(None, "Haskap", conv)
            return "Nothing is shown now; the blank board is there to draw on.", False
        if what == "board":
            item = {"kind": "board", "title": "the board"}
        elif what in ("plan", "options"):
            if not doc.get("task"):
                return "There is no plan yet to show.", True
            if what == "options" and not doc.get("alternatives"):
                return "The plan has no alternatives to compare.", True
            item = {"kind": what, "title": "the plan" if what == "plan" else "the options",
                    "task": str((doc["task"] or {}).get("title") or ""),
                    "version": int((doc["task"] or {}).get("version") or 0),
                    "steps": _steps(doc)}
        elif what in ("run", "change"):
            r = _run(doc, str(a.get("run_id") or ""))
            if r is None:
                return "This conversation has no such run.", True
            item = {"kind": what, "run_id": r["run_id"],
                    "title": "the run's progress" if what == "run" else "the run's change"}
        elif what == "sources":
            from harness.haskap_agents import researcher

            card = researcher.answer_of(doc, str(a.get("answer") or ""))
            if card is None:
                return "The Researcher has given no answer in this conversation yet.", True
            item = {"kind": "sources", "answer": card["id"], "title": "the Researcher's sources",
                    "question": str(card.get("question") or "")[:200],
                    "count": len(card.get("sources") or [])}
        elif what == "file":
            f = library_file(c.state, str(a.get("file") or ""))
            if f is None:
                return f"There is no Library file named {a.get('file')!r}.", True
            item = {"kind": "file", "file": f["id"], "name": f["name"], "title": f["name"],
                    "label": str(f.get("label") or ""), "size": int(f.get("size") or 0),
                    "image": str(f.get("label") or "") in IMAGES}
        else:
            return ("Show the plan, its options, a run, a run's change, a Library file, the "
                    "Researcher's sources, the board, or nothing."), True
        c.share(item, "Haskap", conv)
        return f"It is on the stage for everyone on the call: {item['title']}.", False

    def present(a: dict) -> tuple[str, bool]:
        from harness.voice import stage

        try:
            c = live()
            st = c.present(str(a.get("markdown") or ""), conv)
        except (LookupError, stage.StageError) as exc:
            return str(exc), True
        return (f"Presenting {st['title']}: slide 1 of {st['slides']}. Page it with "
                "[[slide N]] in what you say, or page_stage."), False

    def draw(a: dict) -> tuple[str, bool]:
        from harness.voice import stage

        try:
            c = live()
            c.draw(stage.ink(a.get("shape"), a.get("at"), a.get("to") or "", a.get("label") or ""))
        except (LookupError, stage.StageError) as exc:
            return str(exc), True
        return "Drawn on what is shown (laid out on its anchor).", False

    def page(a: dict) -> tuple[str, bool]:
        try:
            c = live()
        except LookupError as exc:
            return str(exc), True
        got = c.page(int(a.get("slide") or 1), "Haskap")
        return (f"Slide {got} is shown." if got else "No deck is shown."), not got

    def clear(_a: dict) -> tuple[str, bool]:
        try:
            live().clear_ink()
        except LookupError as exc:
            return str(exc), True
        return "Your ink on what is shown is cleared.", False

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
        req = c.ask(action, "Haskap", conv, run_id=run_id, member=member,
                    why=str(a.get("why") or ""), task_version=version)
        return (f"Asked: {req['text']} The person answers on the call; it is not done until "
                "they approve it."), False

    return [
        Spec("share_on_stage", "Show something on the call's stage, as the chat shows it: the "
             "proposed plan with its graph, its options, a run's progress, a run's change, a "
             "Library file, the Researcher's Sources card, the blank board, or nothing. Showing does nothing else: a run still "
             "starts only when the person approves it.", SHARE_SCHEMA, share),
        Spec("present_deck", "Present a short slide deck (a Markdown outline) on the stage, in "
             "the person's theme; it is kept in the chat to present again.", DECK_SCHEMA,
             present),
        Spec("draw_on_stage", "Draw on what is shown: circle, box, underline, arrow, point or "
             "label, placed on an anchor (never coordinates).", INK_SCHEMA, draw),
        Spec("page_stage", "Show slide N of the deck shown.", PAGE_SCHEMA, page),
        Spec("clear_ink", "Clear your ink on what is shown.", _obj({}), clear),
        Spec("ask_person", "Ask the person to approve starting the plan's run, pausing a run, "
             "or removing a member from the call. Only the person does these; they approve or "
             "decline on the call.", ASK_SCHEMA, ask)]
