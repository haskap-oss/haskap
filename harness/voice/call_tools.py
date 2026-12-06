# harness/voice/call_tools.py
# Purpose: What Haskap may do on a voice call beyond talking, as MCP tools beside its own (the same tools, checks and limits as in typed chat): present on the call's stage (show an item as the chat shows it: the plan, a run, its live graph, one of its deliverables rendered as its kind, its pull request's card; a slide deck, the blank board; draw on it by anchors; page it), ask the person to approve an action only the person takes in chat, and ask them to confirm an approval or run change they said (ask_to_do); and the line each member is told while a call is on.
# Used by: harness.haskap_agents.planner (Planner.specs and turn_note, while its conversation
#   has a call), harness.haskap_agents.groupchat (a guest's note on a call), tests/voice/.
#
# Haskap is the stage's only presenter; guests have no tools on a call (they only speak, and ask
# Haskap out loud to show something). Its know-how is one skill file, skills/stage.md, given
# with its call note. Nothing here loosens a control: the stage only shows what the
# conversation already holds (its plan, one of its runs and that run's change, a Library file,
# a deck Haskap wrote; a run's live graph, deliverables and pull request card, read by the page
# from the run's own routes), within Haskap's caps (harness.voice.stage.caps); starting the plan's
# run, pausing a run and removing a member are never done by Haskap: each becomes a request the
# person answers on the call (Approve or Not now), and Approve takes the route typed chat takes
# (harness.voice.call.Call.decide: harness.ui.plan_runs.start, harness.ui.host_runs.pause), under
# the same approval mode and checks. An approval or run change the person says ("approve it",
# "merge it", "move tests to PC 2") is said back in one sentence and done only on their yes
# (harness.voice.call_actions), through the card's own route; ask_to_do only asks.

from __future__ import annotations

from harness.haskap_agents.tools import Spec, _obj
from harness.ui.words import N_, known_saying, saying, saying_text

_STR = {"type": "string"}
# The Library pictures the stage shows (their content type), by their checked type (never SVG:
#   a picture with scripts in it).
IMAGES = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}

SHARE_SCHEMA = _obj({
    "what": {"type": "string",
             "enum": ["plan", "options", "run", "change", "graph", "deliverable", "pr",
                      "file", "sources", "board", "nothing"],
             "description": "plan: the proposed plan with its graph; options: the plan's "
             "alternatives; run: a run's progress; change: a run's change (its diff); graph: "
             "the run's live workflow graph (it updates as steps move; point at a step with "
             "node:<step>); deliverable: one of the run's deliverables rendered as its kind (a "
             "document formatted, a diff, slides, pictures; point at its parts with block:<n>); "
             "pr: the run's pull request card (its state changes in place); file: a "
             "Library file (a picture is shown); sources: the Researcher's answer with its "
             "citations and sources (point at one with source:<n>); board: a blank board to "
             "draw on; nothing: stop showing"},
    "run_id": {**_STR, "description": "run, change, graph, deliverable and pr: which run of "
               "this conversation (default: the latest)"},
    "deliverable": {**_STR, "description": "deliverable: its name or id, as the ledger lists "
                    "it"},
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
           "the Sources card shown), block:<n> (the nth heading, paragraph, list item, table, "
           "picture or code block of the deliverable shown), region:<top | bottom | left | "
           "right | center | top-left | "
           "top-right | bottom-left | bottom-right | title>, slide:<n>"},
    "to": {**_STR, "description": "arrow: the anchor it points to"},
    "label": {**_STR, "description": "A few words written beside it"}}, ["shape", "at"])
PAGE_SCHEMA = _obj({"slide": {"type": "integer", "minimum": 1, "maximum": 40}}, ["slide"])
ASK_SCHEMA = _obj({
    "action": {"type": "string", "enum": ["start_run", "pause_run", "remove_member"]},
    "run_id": {**_STR, "description": "pause_run: which run (default: the latest)"},
    "member": {**_STR, "description": "remove_member: the guest's name"},
    "why": {**_STR, "description": "One short sentence the person reads"}}, ["action"])
DO_SCHEMA = _obj({
    "action": {"type": "string", "enum": ["approve", "go_on", "raise_limit", "fix", "merge",
                                          "move_step", "stop_run", "pause_run"],
               "description": "approve: what waits for their approval (the Done card, a step, "
               "a browser's sign-in, a request on the call); go_on: let the run go on; "
               "raise_limit: raise its spending limit (usd) and go on; fix: Fix it on the pull "
               "request or the failed step; merge: merge the ready pull request; move_step: move "
               "a step that has not run to another machine (step, machine); stop_run, pause_run"},
    "usd": {"type": "number", "description": "raise_limit: the new limit in US dollars"},
    "step": {**_STR, "description": "move_step: the step's name"},
    "machine": {**_STR, "description": "move_step: the machine's name"}}, ["action"])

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
            "ask_person: the person approves it; never say it is done before they do. When the "
            "person asks you to act on the run (approve it, go on, raise its limit, fix it, merge "
            "it, move a step to another machine, stop or pause it), use ask_to_do: the call says "
            "in one sentence what will be done and waits for their yes; never do it on a guess "
            "and never say it is done.\n"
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


# Returns: The finish card of run rid (harness.ui.run_finish, through the run's view): a dict,
#   False when the run has none yet, or None when it cannot be read here (no UI state).
def _finish(state, rid: str):
    if state is None:
        return None
    from harness.ui import host_runs

    code, v = host_runs.view(state, rid)
    if code != 200:
        return None
    return v.get("finish") or False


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
            item = {"kind": "board", "title": N_("the board{#shown on the call's stage}")}
        elif what in ("plan", "options"):
            if not doc.get("task"):
                return "There is no plan yet to show.", True
            if what == "options" and not doc.get("alternatives"):
                return "The plan has no alternatives to compare.", True
            item = {"kind": what, "title": N_("the plan{#shown on the call's stage}")
                    if what == "plan" else N_("the options{#shown on the call's stage}"),
                    "task": str((doc["task"] or {}).get("title") or ""),
                    "version": int((doc["task"] or {}).get("version") or 0),
                    "steps": _steps(doc)}
        elif what in ("run", "change", "graph", "pr"):
            r = _run(doc, str(a.get("run_id") or ""))
            if r is None:
                return "This conversation has no such run.", True
            item = {"kind": what, "run_id": r["run_id"],
                    "title": {"run": N_("the run's progress{#shown on the call's stage}"),
                              "change": N_("the run's change{#shown on the call's stage}"),
                              "graph": N_("the run's workflow{#shown on the call's stage}"),
                              "pr": N_("the pull request{#shown on the call's stage}")}[what]}
            if what == "pr":
                f = _finish(c.state, r["run_id"])
                if f is False:
                    return ("This run has no finish card or pull request yet: it shows once the "
                            "run is done."), True
                if isinstance(f, dict) and (f.get("pr") or {}).get("number"):
                    item["title"] = saying("pull request #{number}{#shown on the call's stage}",
                                           number=f["pr"]["number"])
                elif isinstance(f, dict):
                    item["title"] = N_("the run's result{#shown on the call's stage}")
        elif what == "deliverable":
            import hashlib

            from harness.haskap_agents import run_tools

            folder = run_tools.run_folder(conv, str(a.get("run_id") or ""))
            if folder is None:
                return "This conversation has no run with deliverables yet.", True
            got = run_tools.find_deliverable(folder, str(a.get("deliverable") or ""))
            if got is None:
                return ("That run has no finished deliverable by that name yet; the ledger lists "
                        "the ones it has."), True
            item = {"kind": "deliverable", "run_id": folder.name, "dv": got["id"],
                    "name": got["name"], "entry": got["entry"], "dkind": got["kind"],
                    "version": got["version"], "title": got["name"],
                    "ref": folder.name + "." + hashlib.sha256(
                        got["id"].encode()).hexdigest()[:12]}
        elif what == "sources":
            from harness.haskap_agents import researcher

            card = researcher.answer_of(doc, str(a.get("answer") or ""))
            if card is None:
                return "The Researcher has given no answer in this conversation yet.", True
            item = {"kind": "sources", "answer": card["id"],
                    "title": N_("the Researcher's sources{#shown on the call's stage}"),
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
            return ("Show the plan, its options, a run, a run's change, its graph, one of its "
                    "deliverables, its pull request, a Library file, the Researcher's sources, "
                    "the board, or nothing."), True
        # (The stage shows its title in the person's language; the chat's record and Haskap's
        #   model have it in English.)
        title = item["title"]
        if what in ("board", "plan", "options", "run", "change", "graph", "pr", "sources"):
            said = title if isinstance(title, dict) else known_saying(title)
            item["title"], item["title_en"] = saying_text(said), saying_text(said, english=True)
        c.share(item, "Haskap", conv)
        return (f"It is on the stage for everyone on the call: "
                f"{item.get('title_en') or item['title']}."), False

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
        return (f"Asked: {req.get('en') or req['text']} The person answers on the call; it is "
                "not done until they approve it."), False

    def ask_to_do(a: dict) -> tuple[str, bool]:
        try:
            c = live()
        except LookupError as exc:
            return str(exc), True
        intent = {k: a[k] for k in ("action", "usd", "step", "machine") if a.get(k) is not None}
        planned = c.ask_to_do(intent, doc=conv.doc, speak=False)
        # (Haskap's model is told the sentence in English; the person hears it in their
        #   language.)
        said = planned.get("en") or planned["say"]
        if not planned["ok"]:
            return f"Not asked: {said} Tell the person that, in your words.", True
        return (f"The call asks the person, after your reply: \"{said}\" It is done "
                "only on their yes. Don't ask it again in your words and don't say it is done; "
                "say at most one short sentence before it."), False

    return [
        Spec("share_on_stage", "Show something on the call's stage, as the chat shows it: the "
             "proposed plan with its graph, its options, a run's progress, a run's change, the "
             "run's live graph, one of its deliverables, its pull request card, a Library file, "
             "the Researcher's Sources card, the blank board, or nothing. Showing does nothing "
             "else: a run still starts only when the person approves it.", SHARE_SCHEMA, share),
        Spec("present_deck", "Present a short slide deck (a Markdown outline) on the stage, in "
             "the person's theme; it is kept in the chat to present again.", DECK_SCHEMA,
             present),
        Spec("draw_on_stage", "Draw on what is shown: circle, box, underline, arrow, point or "
             "label, placed on an anchor (never coordinates).", INK_SCHEMA, draw),
        Spec("page_stage", "Show slide N of the deck shown.", PAGE_SCHEMA, page),
        Spec("clear_ink", "Clear your ink on what is shown.", _obj({}), clear),
        Spec("ask_person", "Ask the person to approve starting the plan's run, pausing a run, "
             "or removing a member from the call. Only the person does these; they approve or "
             "decline on the call.", ASK_SCHEMA, ask),
        Spec("ask_to_do", "When the person asks you to act on the run (approve it, go on, raise "
             "its limit, fix it, merge it, move a step to another machine, stop or pause it): "
             "the call says back in one sentence what will be done and waits for their yes; "
             "only then is it done, through the same path as the card's button.", DO_SCHEMA,
             ask_to_do)]
