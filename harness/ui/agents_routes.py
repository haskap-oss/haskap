# harness/ui/agents_routes.py
# Purpose: The API of Haskap's own agent and the group chat around a conversation with it
#   (harness.haskap_agents): listing and starting conversations, posting in the chat box
#   (/invite, /dismiss, @mentions or Haskap), answering a question, inviting and dismissing
#   guests, downloading the workflow that runs the plan, and a turn's stop: Retry, Approve the
#   larger budget, and Stop on a running turn.
# Used by: harness.ui.server (Handler.do_GET and _do_post hand these paths here, after the
#   owner's session and the same-site rule were checked); harness/ui/page/new_planner.js and the
#   conversation box (index.html: a new conversation's request goes to Haskap here).
#
# A turn can take up to 15 minutes, so every call that runs one is started in a worker thread
# and answered at once (202): starting a conversation gives a job to follow until its id is
# known; anything else is followed by reading the conversation, whose "speaking" says a turn is
# running and "error" says why the last one this window ran failed. One turn at a time per
# conversation (harness.haskap_agents' own lock; a second is 409). Errors: AgentError 400 (404
# for a conversation that does not exist), Busy 409, HostUnavailable 400. Every write is made by
# harness.haskap_agents; this module writes no file.
#
# GET  /api/agents                          conversations, connections, guests
# POST /api/agents/planner {request, connection, spoken, request_id, attachments,
#                           acknowledge_partial, workflow, intent, effort, library}
#                                           start (202 {job, id}: the conversation is made at
#                                           once, its first turn runs in the background); the
#                                           files attached (checked as UIState._sendable checks
#                                           them), or one of the person's workflows as its
#                                           starting point; intent "agent"
#                                           (New agent): Haskap is to make an agent; "workflow"
#                                           (New workflow): a workflow to run again; pack: the
#                                           skill pack chosen in the Catalog; opening: true
#                                           keeps Haskap's opening as the first message
# GET  /api/agents/opening?for=agent|workflow|entry&pack=<id>
#                                           Haskap's own first message of New agent or New
#                                           workflow, with three suggestions (no model call)
# POST /api/agents/planner/call {connection, effort, request_id}
#                                           a conversation for a voice call started on a
#                                           fresh chat (200 {id}): no message, no turn; the
#                                           first thing said is its request and title
# GET  /api/agents/conversations            the sidebar's list: conversations with Haskap
# GET  /api/agents/c/<id>/plan, POST /api/agents/c/<id>/start    a plan's start form, and its
#                                           run on the LangGraph host (harness.ui.plan_runs)
# GET  /api/agents/job/<job>                {state: running|done|failed, id, error}
# GET  /api/agents/c/<id>                   the view (+ roster, + error, + the
#                                           plan's limit now when its stop is a plan_limit,
#                                           + here: the In this chat button, who's on what, idle
#                                           agents; + floor: who speaks, who waits;
#                                           + workspace: {exists, files} of Haskap's own
#                                           workspace, whose panel harness.ui.
#                                           workspace_routes serves)
# POST /api/agents/c/<id>/say {text, spoken, attachments, acknowledge_partial, library}
#                                           chat box (202); files go to Haskap, checked
#                                           as a first message's are; Library items (their
#                                           ids) are held for the next run; taken while an
#                                           agent of the group chat speaks (the person goes
#                                           first: its reply stops), 409 while Haskap's turn
#                                           runs
# POST /api/agents/c/<id>/library-remove {item}                  remove a Library item from
#                                           the next run (200 view)
# POST /api/agents/c/<id>/answer {choice, note}                  answer the question (202)
# POST /api/agents/c/<id>/survey {answers: [{choice} | {other}]}  answer Haskap's questions (202)
# POST /api/agents/c/<id>/survey-reject                          reject them (202)
# POST /api/agents/c/<id>/invite {guest, connection}             invite a guest (200 view)
# POST /api/agents/c/<id>/invite {guest, suggested: true, yes?}   answer a card that offers one:
#                                           Haskap's suggestion, or an agent that would like to
#                                           join (202); yes: false is Not now (200 view)
# POST /api/agents/c/<id>/places {open? | places?}                whether agents may join this chat
#                                           by themselves, and its places (200 view;
#                                           harness.haskap_agents.places)
# POST /api/agents/c/<id>/chat-spread {on}                        Spread models for this chat's
#                                           agents, who pick their models again (200 view)
# GET, POST /api/agents/chat-places {start? , most?}              Settings: the places new chats
#                                           start with, the most Haskap sets in Full auto
#                                           ({start, most, fewest, ceiling})
# POST /api/agents/c/<id>/new-chat {suggestion, start: bool}    the chat of its own Haskap
#                                           suggested for another goal: true makes it and runs its
#                                           first turn (202 {id}); false keeps the goal in this
#                                           chat, where Haskap goes on with it (202)
# POST /api/agents/c/<id>/dismiss {guest}                        Remove, under In this chat: it leaves
#                                           (one speaking is stopped first; 200 view)
# POST /api/agents/c/<id>/retry                                  retry the stopped turn (202)
# POST /api/agents/c/<id>/approve-more                           the larger request budget,
#                                           then the stopped turn retried (202)
# POST /api/agents/c/<id>/stop              stop the running turn (202; 409 when none runs)
# POST /api/agents/c/<id>/place {version, step, machine}         run a step of the plan, with its
#                                                                 route, on a machine ("local":
#                                                                 this PC)
# POST /api/agents/c/<id>/spread {version, on}                   Spread models for the plan, as the
#                                                               person set it on its card (200 view)
# POST /api/agents/c/<id>/save-agent {version}                   save the agent Haskap proposed
#                                           as one of the person's (200 view)
# POST /api/agents/c/<id>/retry-guest {card}                     ask a guest again whose card
#                                           says it could not answer (202); nothing is sent
#                                           while its plan's recorded limit stands
# GET  /api/agents/c/<id>/workflow          the haskap-host/1 workflow that runs its plan, to
#                                           save
# POST /api/agents/<agent id>/roster {models: [{route, model}]}  an agent's roster of models in
#                                           order (Haskap, a guest, an agent of the person's:
#                                           harness.haskap_agents.spread); {default: true} puts a
#                                           built-in guest's back to its default; 200 {ok, roster,
#                                           follows_default}, 400 {ok: false, error} in plain words
# POST /api/agents/<agent id>/handle {handle}  its @ name ("" goes back to its name's own;
#                                           harness.haskap_agents.handles); 200 {ok, handle,
#                                           handle_set}, 400 {ok: false, error} in plain words
# POST /api/agents/<agent id>/color {color}  an agent's color (its mark in group chats;
#                                           harness.haskap_agents.colors): a palette name or
#                                           "#rrggbb"; 200 {ok, color}
# GET  /api/agents/<agent id>/avatar        its picture, a PNG (404: none)
# POST /api/agents/<agent id>/avatar {data | remove}   saves its picture (base64, re-encoded:
#                                           harness.haskap_agents.avatars) or removes it;
#                                           read by harness.ui.server up to AVATAR_BODY
# POST /api/agents/c/<id>/allow {ask, yes}  the person's answer to an agent asking to speak (or
#                                           Haskap asking to reply to the agents) (202)
# POST /api/agents/c/<id>/agent-answer {id, choice, answer}  the person's answer to a question
#                                           an agent asked (its ask_you; groupchat.answer_agent):
#                                           said in the chat to that agent (202)
# GET  /api/memory, POST /api/memory/..., POST /api/agents/c/<id>/memory   project memory
#                                           (harness.ui.memory_routes)
# GET  /api/composer/models, POST /api/composer/model, /api/composer/pin   the composer's
#                                           model picker (harness.ui.model_picker)
# GET/POST /api/entry-accounts..., /api/entry-signin/<id>...   catalog entries' own accounts,
#                                           and a pack's sign-in with its vendor
#                                           (harness.ui.entry_accounts_routes)
# GET/POST /api/run-keys, POST /api/run-keys/remove   the person's keys for runs
#                                           (harness.ui.run_keys_routes)
# GET  /api/entry-setup, /api/entry-memory, /api/entry-services, /api/entries/<id>/...,
#      POST ...                             an installed
#                                           entry's Setup (harness.ui.entry_setup_routes)

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import secrets
import threading
import time
from pathlib import Path

from harness.platform import native
from harness.runtime import once
from harness.ui.words import tr, tr_known

_log = logging.getLogger(__name__)
_ID = re.compile(r"^planner-[0-9a-f]{16}$")
_JOB = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# Jobs that start a conversation: job -> {"state", "id", "error", "at"}; the last error of a
# background turn, by conversation id.
_JOBS: dict[str, dict] = {}
_ERRORS: dict[str, str] = {}
# Conversations whose turn was asked for and has not finished (it reads as speaking from the
# moment it is accepted, so a page following it keeps reading until it ends); start requests
# answered: id -> answer.
_STARTING: set[str] = set()
_STARTED: dict[str, dict] = {}
_MU = threading.Lock()
# One conversation made for a voice call at a time (so a request_id resent at once makes one).
_CALL_MU = threading.Lock()
# How long a finished job is kept to be read.
JOB_TTL = 3600.0


# Returns: (status, answer) for an error a haskap_agents call raised.
def _error(exc: Exception) -> tuple[int, dict]:
    from harness.haskap_agents import conversation, hosting

    if isinstance(exc, conversation.Busy):
        return 409, {"error": str(exc), "kind": "busy"}
    if isinstance(exc, hosting.HostUnavailable):
        return 400, {"error": str(exc), "kind": "host_unavailable"}
    if isinstance(exc, conversation.AgentError):
        missing = "cannot be read" in str(exc) or "is not a" in str(exc)
        return (404 if missing else 400), {"error": str(exc), "kind": "agent"}
    raise exc


# The most bytes of an agent picture's request (harness.haskap_agents.avatars.MAX_BYTES, base64).
AVATAR_BODY = 7 * 1024 * 1024


# Answers POST /api/agents/<id>/avatar: {"data": the picture, base64 (a data: URL's is taken as
#   it is)} saves it; {"remove": true} removes it. Haskap's mark is its logo: it has none.
# Returns: (status, {ok, avatar (its version, "" for none)} or {ok: false, error}).
def avatar_post(agent_id: str, body: dict) -> tuple[int, dict]:
    import base64
    import binascii

    from harness.haskap_agents import avatars, spread

    if agent_id == spread.HASKAP or agent_id not in spread.agent_ids():
        return 404, {"ok": False, "error": tr("There is no such agent.")}
    if body.get("remove") is True:
        avatars.remove(agent_id)
        return 200, {"ok": True, "avatar": ""}
    data = str(body.get("data") or "")
    data = data.split(",", 1)[1] if data.startswith("data:") and "," in data else data
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return 400, {"ok": False, "error": tr("The picture could not be read.")}
    try:
        return 200, {"ok": True, "avatar": avatars.save(agent_id, raw)}
    except avatars.AvatarRefused as exc:
        return 400, {"ok": False, "error": tr("The picture was not kept: {why}.", why=str(exc))}
    except OSError:
        return 500, {"ok": False, "error": tr("Your settings could not be saved.")}


# Runs fn in a worker thread; its failure is kept as cid's last error (or the job's).
def _background(fn, *, cid: str = "", job: str = "") -> None:
    def run() -> None:
        try:
            _run()
        finally:
            with _MU:
                _STARTING.discard(cid)
            if cid:
                from harness.haskap_agents import conversation

                conversation.drop_stop(cid)

    def _run() -> None:
        try:
            out = fn()
            if job:
                with _MU:
                    _JOBS[job].update(state="done", id=str((out or {}).get("id") or ""))
        except Exception as exc:  # noqa: BLE001 - said on the page, never lost
            from harness.haskap_agents import conversation

            why = str(exc) if isinstance(exc, conversation.AgentError | RuntimeError) \
                else f"{type(exc).__name__}: {exc}"
            with _MU:
                if job:
                    _JOBS[job].update(state="failed", error=why[:2000])
                if cid:
                    _ERRORS[cid] = why[:2000]

    if cid:
        with _MU:
            _ERRORS.pop(cid, None)
            _STARTING.add(cid)
    threading.Thread(target=run, name=f"agents-{cid or job}", daemon=True).start()


# Starts a job for a call that makes a conversation (or runs the first turn of conversation
# cid, whose failure is then also kept as its last error). Returns: (202, {"job"}).
def _job(fn, cid: str = "") -> tuple[int, dict]:
    job = secrets.token_urlsafe(18)
    now = time.time()
    with _MU:
        for k in [k for k, v in _JOBS.items() if v["state"] != "running" and now - v["at"] > JOB_TTL]:
            _JOBS.pop(k, None)
        _JOBS[job] = {"state": "running", "id": "", "error": "", "at": now}
    _background(fn, job=job, cid=cid)
    return 202, {"job": job}


# Returns: GET /api/agents: {"planner": [...] (the conversations with Haskap, newest first),
#   "connections" (model references usable now), "guests" ([{id, name, does}])}.
@once.answer()
def overview() -> dict:
    from harness.catalog import agent_trash
    from harness.haskap_agents import hosting, planner

    return {"planner": planner.listing(),
            "connections": hosting.connected_refs(paid=True),
            "guests": [{"id": g.id, "name": g.name, "does": tr_known(g.does)}
                       for g in agent_trash.guests()]}


# Returns: (status, the conversation's view with "roster" and "error" (the last background
#   turn's failure, "" when none)).
def view(cid: str) -> tuple[int, dict]:
    from harness.haskap_agents import groupchat, planner

    try:
        out = planner.get(cid)
        # A report whose run ended is put on its card (harness.haskap_agents.research).
        if waits_for_report(out):
            from harness.haskap_agents import research

            research.settle(cid)
            out = planner.get(cid)
        # A crew's lines in this person's language, and teammates' messages translated for them.
        with contextlib.suppress(Exception):
            from harness.crews import translate
            from harness.haskap_agents import conversation

            translate.for_reader(out, conversation.store(None))
        from harness.catalog import agent_trash

        # A guest the person deleted (in Trash) cannot be invited: it is not on the roster.
        gone = agent_trash.removed_guests()
        out["roster"] = [g for g in groupchat.roster_of(out) if g["id"] not in gone]
        # Who's here (the In this chat button, who's on what, the agents to ask about in the corner
        # notification) and the floor (who speaks now, who waits: harness.haskap_agents.floor).
        from harness.haskap_agents import floor

        out["here"] = groupchat.here(out)
        out["floor"] = floor.of(cid).view()
        if out["floor"]["busy"]:
            out["speaking"] = True
        out["memory_state"] = memory_state(out)
        # Haskap's own workspace, for its button (harness.ui.workspace_routes has the files).
        from harness.haskap_agents import workspace

        space = workspace.Workspace(cid)
        out["workspace"] = {"exists": space.exists(),
                            "files": space.listing("", limit=0)["files"] if space.exists() else 0}
        from harness.haskap_agents import hosting

        if (out.get("stop") or {}).get("kind") == "plan_limit":
            # The limit as it stands now (a reset passed, a Try again allowed), for the page.
            out["limit_now"] = hosting.limit_now(out.get("connection") or "")
        for c in out.get("cards") or []:
            if (c.get("stop") or {}).get("kind") == "plan_limit" and not c.get("retried"):
                c["limit_now"] = hosting.limit_now(c.get("connection") or "")
    except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
        return _error(exc)
    with _MU:
        out["error"] = _ERRORS.get(cid, "")
        if cid in _STARTING:
            out["speaking"] = True
    out["crew_info"] = crew_info(cid, out)
    if out["crew_info"]:
        say_what_was_left_out(out.get("messages") or [], str(out["crew_info"].get("you") or ""))
    return 200, out


# What view(cid) is made of, to tell without making it that it is the same (Handler._unchanged).
# Returns: (the files: the conversation's own, and those that say how what it names is called, looks
#   and is set; a mark of what of it is in this process alone: who speaks and what they do and write,
#   and its record as its open session has it), or None when that cannot be told.
def view_made_of(cid: str) -> tuple[list[tuple[Path, str]], str] | None:
    from harness import paths
    from harness.entries import local_pins
    from harness.haskap_agents import activity, conversation, drafts, floor, workspace

    store, config = conversation.store(), paths.config_dir()
    files = [(store, f"{cid}*"), (store, f"{cid}.memory/activity.jsonl"), (store, f"{cid}.gateway/*.json"),
             (config, "*.json"), (paths.state_dir(), "*.json"), (paths.data_dir(), "custom-entries/records.json"),
             (local_pins.root(), "*.json"),
             *((config, f"{folder}/*") for folder in
               ("custom-agents", "agent-trash", "agent-avatars", "saved-workflows", "imported-workflows"))]
    with _MU:
        now = [_ERRORS.get(cid, ""), cid in _STARTING]
    live, space = conversation.open_now(cid), workspace.Workspace(cid)
    try:
        now += [conversation.speaks(cid), live is not None and live.session is not None, live and live.doc,
                drafts.of(cid), activity.running_now(cid), floor.of(cid).view(),
                space.listing("", limit=0)["files"] if space.exists() else None]
        return files, native.part("kept").stamp(now)
    except Exception:  # noqa: BLE001 - what is odd here is told by the view itself, made each time
        return None


# Returns: Whether conversation view ``v`` has a cited report that is being made.
def waits_for_report(v: dict) -> bool:
    return any(a.get("status") == "researching" for a in v.get("answers") or [])


# Returns: Whether conversation view ``v`` is made of these alone: not a crew's, which is on others'
#   computers too, and none that says how a plan's limit stands at this time, or waits for a report.
def settled(v: dict) -> bool:
    return not (v.get("crew") or "limit_now" in v or any("limit_now" in c for c in v.get("cards") or [])
                or waits_for_report(v))


# Marks each of the person's own ``messages`` in a crew ("left_out") that their teammates get without something, since it
#   looked like a secret: they would wonder why it is not there. ``you``: who they are in the crew.
def say_what_was_left_out(messages: list[dict], you: str) -> None:
    from harness.record import redaction

    clean, known = None, hashlib.sha256("\0".join(redaction.known_secrets()).encode("utf-8", "replace")).digest()
    for m in messages:
        text = m.get("text")
        if m.get("who") != "person" or m.get("from") not in (None, "", you) or not isinstance(text, str):
            continue
        key = hashlib.sha256(known + text.encode("utf-8", "replace")).digest()
        found = _LEFT_OUT.get(key)
        if found is None:
            clean = clean or redaction.cleaning()
            if len(_LEFT_OUT) >= LEFT_OUT:
                _LEFT_OUT.clear()
            found = _LEFT_OUT[key] = redaction.taken_out(text) or clean(text) != text
        if found:
            m["left_out"] = True


# What was found of the messages looked at so (by a sha256 of each with the secrets known then), and how many are
# remembered: about 1 MB of them.
_LEFT_OUT: dict[bytes, bool] = {}
LEFT_OUT = 8192


# Returns: The crew of conversation ``cid`` as the page draws it (harness.crews.node
#   crew_view: who is in it, who you are, the rules, the lead), or None when it is no crew's
#   or Crews is off. A mirror whose crew record is gone still names its crew (doc["crew"]).
def crew_info(cid: str, doc: dict) -> dict | None:
    if not doc.get("crew"):
        return None
    from harness.crews import node as node_mod
    from harness.crews import store

    node = node_mod.current()
    if node is None:
        return {"id": doc["crew"].get("id"), "name": doc["crew"].get("name", ""),
                "role": doc["crew"].get("role"), "off": True}
    found = node.crew_of_conversation(cid)
    if found is None:
        return {"id": doc["crew"].get("id"), "name": doc["crew"].get("name", ""),
                "role": doc["crew"].get("role"), "gone": True}
    try:
        return node.crew_view(found["id"])
    except store.CrewsError:
        return None


# Returns: Where project memory stands in planner conversation view ``v``: {"available" (it
#   has a project with memory on), "on" (the person did not turn it off here), "given" (how
#   many facts the planner was given), "project" (its name)}.
def memory_state(v: dict) -> dict:
    from harness.memory import settings as memory_settings

    p = v.get("project") if isinstance(v.get("project"), dict) else {}
    path = str(p.get("path") or "")
    return {"available": bool(path) and memory_settings.is_on(path),
            "on": v.get("memory") is not False, "given": len(v.get("memory_given") or []),
            "project": str(p.get("name") or "")}


# Returns: (items, error) for the Library items a message is sent with (body "library": their
#   ids): each as harness.record.library_inputs.brief gives it, or error (status, answer) for
#   ids that are not items, or items that are gone; nothing is changed then.
def library_from(body: dict):
    from harness.record import library_inputs

    ids = body.get("library") or []
    try:
        return library_inputs.lookup(ids), None
    except ValueError as exc:
        return [], (422, {"error": str(exc), "kind": "library"})


# Returns: (files, error) for a start request's body: the files the new conversation starts
#   from (planner.create's argument, None when none are given), or error (status, answer) when
#   it is refused; nothing is changed then.
#   Files: checked by UIState._sendable (attachments.check_sendable for the planner: none still
#   being read or failed, a partly read one only once acknowledged, the per-message limits),
#   given to the agent as reference material (attachments.for_agent, with its readers), copied
#   read-only for its tools.
def start_from(state, body: dict):
    from harness.documents import attachments

    files = None
    ids = body.get("attachments") or []
    ack = body.get("acknowledge_partial") or []
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) \
            or not isinstance(ack, list):
        return None, (400, {"error": tr("The attached files could not be read.")})
    if ids:
        recs, err = state._sendable(ids, ack)
        if err is not None:
            return None, err
        root = state.tickets_root
        order = [r["id"] for r in recs]
        pictures = {r["id"]: n for n, r in
                    enumerate([r for r in recs if r.get("kind") == "image"], 1)}

        def copy(place):
            attachments.view_folder(root, order, place)
            attachments.view_pictures(root, list(pictures), place)

        files = {"files": [{"id": r["id"], "name": r.get("name", ""), "kind": r.get("kind", ""),
                            "path": attachments.view_path(r),
                            "picture": "1" if r["id"] in pictures else ""} for r in recs],
                 "text": attachments.for_agent(root, order, pictures=pictures, tools=True,
                                               readers=attachments.readers_ready()),
                 "copy": copy, "recs": recs}
    return files, None


# Returns: GET /api/agents/conversations: {"planner": the conversations with Haskap, newest
#   first (harness.haskap_agents.conversation.listing), each with "speaking" true also while
#   its first turn is being started here}.
def sidebar() -> dict:
    from harness.haskap_agents import planner

    rows = planner.listing()
    with _MU:
        starting = set(_STARTING)
    for r in rows:
        if r.get("id") in starting:
            r["speaking"] = True
    return {"planner": rows}


# Returns: What sidebar's answer is made of beside the conversations' records: the conversations
#   someone speaks in now, and those whose first turn is being started.
def sidebar_now() -> tuple[list[str], list[str]]:
    from harness.haskap_agents import conversation

    with _MU:
        starting = sorted(_STARTING)
    return conversation.speaking(), starting


# Returns: (409, busy) when a turn of cid is running now, else None.
def _busy(cid: str):
    status, v = view(cid)
    if status != 200:
        return status, v
    if v.get("speaking"):
        return 409, {"error": tr("Someone is speaking in this conversation; wait for them to "
                                 "finish."), "kind": "busy"}
    return None


# Returns: Whether an agent of conversation ``cid``'s group chat (not Haskap) speaks now or
#   waits for the floor (harness.haskap_agents.floor): the person's message then goes first.
def _agents_speaking(cid: str) -> bool:
    from harness.haskap_agents import floor

    return floor.of(cid).agents_busy()


# Returns: (status, GET /api/agents/opening?for=agent|workflow|entry&pack=<id>): Haskap's own first
#   message of New agent, New workflow or New entry (harness.haskap_agents.opening.assemble), from the
#   catalog and the names of the files of the window's repository, with no model call; 400 for
#   another kind or a pack that is not a listed skill pack.
def opening_of(state, kind: str, pack: str = "") -> tuple[int, dict]:
    from harness.haskap_agents import opening
    from harness.ui import host_runs

    project = host_runs._project(state)
    try:
        return 200, opening.assemble(str(kind or ""), pack=str(pack or ""),
                                     repo=project["path"] if project else None)
    except ValueError as exc:
        return 400, {"error": str(exc)}


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    from harness.ui import (
        entry_accounts_routes,
        entry_setup_routes,
        memory_routes,
        model_picker,
        plan_runs,
        run_keys_routes,
    )

    if plan_runs.get(handler, path, query) or memory_routes.get(handler, path, query) \
            or model_picker.get(handler, path, query) \
            or entry_accounts_routes.get(handler, path, query) \
            or entry_setup_routes.get(handler, path, query) \
            or run_keys_routes.get(handler, path, query) \
            or agent_views_get(handler, path, query):
        return True
    # A proposed workflow's graph (harness.ui.saved_workflow_routes).
    from harness.ui import saved_workflow_routes

    if saved_workflow_routes.get(handler, path, query):
        return True
    if path == "/api/agents":
        handler._json(200, overview())
        return True
    if path == "/api/agents/conversations":
        from harness.haskap_agents import conversation

        handler._kept(sidebar, [(conversation.store(), "planner-*")], sidebar_now())
        return True
    if path == "/api/agents/opening":
        handler._json(*opening_of(handler.state, (query.get("for") or [""])[0],
                                  (query.get("pack") or [""])[0]))
        return True
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/avatar$", path)
    if m:
        # An agent's picture as a PNG (harness.haskap_agents.avatars), or 404 when it has none.
        from harness.haskap_agents import avatars

        data = avatars.read(m.group(1))
        if data is None:
            handler._json(404, {"error": tr("This agent has no picture.")})
        else:
            handler._send(200, data, "image/png", cache="private, max-age=31536000, immutable")
        return True
    m = re.match(r"^/api/agents/job/([^/]+)$", path)
    if m:
        with _MU:
            j = dict(_JOBS.get(m.group(1)) or {}) if _JOB.match(m.group(1)) else {}
        handler._json(200 if j else 404, j or {"error": tr("no such job")})
        return True
    m = re.match(r"^/api/agents/c/([^/]+)(/workflow)?$", path)
    if m:
        cid = m.group(1)
        if not _ID.match(cid):
            handler._json(404, {"error": tr("no such conversation")})
            return True
        if not m.group(2):
            made_of = view_made_of(cid)
            if made_of is not None and handler._unchanged(*made_of):
                return True
        status, v = view(cid)
        if not m.group(2) or status != 200:
            if not settled(v):
                handler._asked = None
            handler._json(status, v, clock=("activity", "now"))
            return True
        if not v.get("workflow"):
            handler._json(404, {"error": tr("This conversation has no workflow yet.")})
            return True
        import json

        handler._download(json.dumps(v["workflow"], indent=1).encode(),
                          f"{cid}-workflow.json", "application/json")
        return True
    return False


# Returns: Why ``text`` cannot be sent as it is ("" when it can): it invites (/invite) or
#   @mentions a guest the person deleted (harness.catalog.agent_trash), which no conversation
#   invites until it is restored from Trash.
def removed_guest_in(text: str) -> str:
    from harness.catalog import agent_trash
    from harness.haskap_agents import groupchat

    # A saved agent of the person's whose "Available to @mention in chats" is off, too.
    off = groupchat.unmentionable_in(text)
    if off:
        return off
    gone = agent_trash.removed_guests()
    if not gone:
        return ""
    from harness.haskap_agents import handles

    every = handles.every()
    named = [a for _, _, a in handles.spans(handles.plain(text), every)]
    m = re.match(r"^/invite\s+@?(\S.*)$", text.strip(), re.IGNORECASE)
    if m:
        named.append(handles.named(m.group(1), every))
    for a in named:
        if a is not None and a.id in gone:
            return tr("You deleted the {name}, so it cannot join. Restore it from Trash "
                      "(Settings, System, Trash) to invite it.", name=a.name)
    return ""


# Answers the GETs of an agent's View agent and View details (page/myagents.js):
#   GET /api/agents/joiners?saved=1   the composer's @ list: the agents that join conversations,
#                                     then the person's saved agents that may be @mentioned
#                                     (harness.ui.agents_page.joiners); without saved=1 the
#                                     server's own answer (the built-in guests only)
#   GET /api/agents/<id>/details      View details of agent <id> (harness.ui.agent_details)
#   GET /api/agents/c/<cid>/agent-details   View details of the agent Haskap proposed in
#                                     conversation <cid> (its proposed fields)
# Returns: True when it answered.
def agent_views_get(handler, path: str, query: dict) -> bool:
    from harness.ui import agent_details, agents_page

    if path == "/api/agents/chat-places":
        from harness.haskap_agents import places

        handler._json(200, places.settings())
        return True
    if path == "/api/agents/joiners" and (query.get("saved") or [""])[0] == "1":
        handler._json(200, agents_page.joiners(saved=True))
        return True
    m = re.match(r"^/api/agents/c/([^/]+)/agent-details$", path)
    if m:
        if not _ID.match(m.group(1)):
            handler._json(404, {"error": tr("no such conversation")})
            return True
        status, v = view(m.group(1))
        if status != 200:
            handler._json(status, v)
            return True
        got = agent_details.of_proposal(v.get("agent") or {})
        handler._json(200 if got else 404, got or {"error": tr("Haskap has not proposed an agent here.")})
        return True
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/details$", path)
    if m and m.group(1) not in ("c", "job"):
        got = agent_details.details(m.group(1))
        handler._json(200 if got else 404, got or {"error": tr("There is no such agent.")})
        return True
    return False


# Answers POST /api/agents/<id>/mention {"on": bool}: an agent of the person's "Available to
#   @mention in chats" switch in its View agent (harness.catalog.custom.set_mention). Returns:
#   True when it answered ((200, {"ok", "on"}), 400 for no on, 404 for an agent that is not one of
#   the person's).
def agent_mention_post(handler, path: str, body: dict) -> bool:
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/mention$", path)
    if not m:
        return False
    from harness.catalog import custom

    if not isinstance(body.get("on"), bool):
        handler._json(400, {"ok": False, "error": tr("Say whether it is available to @mention.")})
        return True
    try:
        a = custom.set_mention(m.group(1), body["on"])
    except KeyError:
        handler._json(404, {"ok": False, "error": tr("Only an agent of yours can be changed here.")})
        return True
    except OSError:
        handler._json(500, {"ok": False, "error": tr("Your agent could not be saved.")})
        return True
    # (The composer's @ list reads its agents again: page/composer.js.)
    handler._json(200, {"ok": True, "on": a.mention})
    return True


# Answers POST /api/agents/planner/call {connection, effort, request_id}: a conversation with
#   Haskap for a voice call started on a fresh chat (harness.haskap_agents.planner
#   .create_for_call), on the connection and effort a first message would be sent with, and on
#   the project it would start on. Nothing is said in it and no turn runs: the page starts the
#   call in it (POST /api/voice/call {op: "start"}). Refused, with no conversation made, when
#   calls cannot run here (harness.voice.call_route.ready: 409); while the voices are still to be
#   downloaded, or install, the conversation is made and the call asks or waits for them.
# Returns: (200, {"id"}) (with "repeated" for a request_id answered before), or (status,
#   {"error", "kind"?}).
def call_conversation(state, body: dict) -> tuple[int, dict]:
    from harness.haskap_agents import planner
    from harness.voice import call_route

    conn = str(body.get("connection") or "").strip()
    if not conn:
        return 400, {"error": tr("Choose Haskap’s model first."), "kind": "no_planner"}
    rid = str(body.get("request_id") or "").strip()[:128]
    with _CALL_MU:
        with _MU:
            again = _STARTED.get("call:" + rid) if rid else None
        if again:
            return 200, {**again, "repeated": True}
        wait = call_route.ready()
        if wait is not None and wait[0] >= 400 and wait[1].get("kind") != "voices_needed":
            return wait
        try:
            from harness.ui import host_runs

            project = host_runs._project(state)
            if project:
                from harness import memory

                memory.sync(project["path"], host_runs.root_of(state))
            conv = planner.create_for_call(conn, project=project,
                                           effort=str(body.get("effort") or "").strip())
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            return _error(exc)
        out = {"id": conv.id}
        if rid:
            with _MU:
                if len(_STARTED) > 512:
                    _STARTED.clear()
                _STARTED["call:" + rid] = dict(out)
    return 200, out


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
# A crew's conversation on a member's Haskap is a mirror of the host's (harness.crews.chat):
#   its chat box sends to the host (harness.ui.crews_routes.say_in_mirror); everything that
#   would plan, ask, run or bring an agent in here is refused, said in words (only the host's
#   Haskap does those).
# Returns: Whether ``path`` was a mirror's and is answered.
# A message of yours in your own conversation ``cid``, for Crews (harness.ui.crews_routes
#   host_say): people of yours it @mentions are brought in (the conversation becomes a crew
#   first). A message only for people is said at once, even while Haskap speaks, and Haskap
#   takes no turn; answered here then.
# Returns: Whether it was answered.
def _crew_say(handler, cid: str, said: str, body: dict) -> bool:
    if not said or body.get("attachments") or not _ID.match(cid):
        return False
    from harness.crews import store
    from harness.ui import crews_routes

    try:
        got = crews_routes.host_say(cid, said)
    except store.CrewsError as exc:
        handler._json(400, {"error": store.shown(exc), "kind": "crew"})
        return True
    if got is None or not got["only_people"]:
        return False
    crews_routes.say_to_people(cid, said, spoken=body.get("spoken") is True)
    handler._json(202, {"accepted": True, "crew": got})
    return True


def _mirror_post(handler, path: str, body: dict) -> bool:
    m = re.match(r"^/api/agents/c/(planner-[0-9a-f]{16})/([a-z-]+)$", path)
    if not m:
        return False
    from harness.ui import crews_routes

    crew = crews_routes.mirror_of(m.group(1))
    if crew is None:
        return False
    if m.group(2) == "say":
        text = body.get("text") if isinstance(body.get("text"), str) else ""
        if not text.strip():
            handler._json(400, {"error": tr("Say something.")})
            return True
        if body.get("attachments"):
            handler._json(409, {"error": tr("Files go to Haskap on the crew host's computer: "
                                            "send them from there, or describe them here."),
                                "kind": "crew"})
            return True
        handler._json(*crews_routes.say_in_mirror(crew, text.strip()))
        return True
    host = next((x["name"] for x in crew.get("members") or [] if x["id"] == crew.get("host")),
                tr("the host"))
    handler._json(409, {"error": crews_routes.mirror_refusal(crew["name"], host),
                        "kind": "crew"})
    return True


def post(handler, path: str, body: dict) -> bool:
    from harness.haskap_agents import groupchat, planner
    from harness.ui import (
        entry_accounts_routes,
        entry_setup_routes,
        memory_routes,
        model_picker,
        plan_runs,
        run_keys_routes,
    )

    body = body if isinstance(body, dict) else {}
    if _mirror_post(handler, path, body):
        return True
    if agent_mention_post(handler, path, body):
        return True
    if plan_runs.post(handler, path, body) or memory_routes.post(handler, path, body) \
            or model_picker.post(handler, path, body) \
            or entry_accounts_routes.post(handler, path, body) \
            or entry_setup_routes.post(handler, path, body) \
            or run_keys_routes.post(handler, path, body):
        return True
    # Save workflow, and a plan's Save as workflow (harness.ui.saved_workflow_routes).
    from harness.ui import saved_workflow_routes

    if saved_workflow_routes.post(handler, path, body):
        return True
    text = lambda k: str(body.get(k) or "").strip()  # one field as text
    if path == "/api/agents/planner/call":
        handler._json(*call_conversation(handler.state, body))
        return True
    if path == "/api/agents/planner":
        if not text("request") or not text("connection"):
            handler._json(400, {"error": tr("Say what you want done, and choose a connection.")})
            return True
        req, conn, spoken = text("request"), text("connection"), body.get("spoken") is True
        rid = text("request_id")[:128]
        with _MU:
            again = _STARTED.get(rid) if rid else None
        if again:
            handler._json(202, {**again, "repeated": True})
            return True
        files, err = start_from(handler.state, body)
        if err is not None:
            handler._json(*err)
            return True
        library, err = library_from(body)
        if err is not None:
            handler._json(*err)
            return True
        try:
            from harness.ui import host_runs

            project = host_runs._project(handler.state)
            if project:
                # What finished runs verified, read into the project's memory first.
                from harness import memory

                memory.sync(project["path"], host_runs.root_of(handler.state))
            # New agent, New workflow or New entry opened with Haskap's own message (body "opening":
            # true): assembled again here from the catalog, never taken from the page, and kept
            # as the conversation's first message.
            from harness.haskap_agents import opening

            said = ""
            if body.get("opening") is True and text("intent") in opening.KINDS:
                status, got = opening_of(handler.state, text("intent"), text("pack"))
                said = got.get("text", "") if status == 200 else ""
            conv = planner.create(req, conn, spoken=spoken, files=files, project=project,
                                  intent=text("intent"),
                                  effort=text("effort"), agent=text("agent"),
                                  pack=text("pack"), opening=said)
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        if files:
            from harness.documents import attachments

            # Sent once: the files are this conversation's now.
            attachments.bind(handler.state.tickets_root, files["recs"], conv.id,
                             str(conv.doc["messages"][-1]["at"]))
        if library:
            # Items from the person's Library: held for the conversation's next run.
            conv.attach_library(library, by="person")
        # People of yours the request @mentions (Crews): brought in, the conversation a crew.
        from harness.crews import store as crews_store
        from harness.ui import crews_routes

        try:
            crews_routes.host_say(conv.id, req)
        except crews_store.CrewsError:
            _log.exception("crews: the people a new conversation mentions were not brought in")
        with _MU:
            _STARTING.add(conv.id)
        # Its first turn, then the guests it invited (they speak, leave, and it replies), then
        # the agents the request @mentions (they join and answer it).
        status, out = _job(lambda: groupchat.first_mentions(
            conv.id, groupchat.follow_invites(conv.id, planner.first_turn(conv))),
                           cid=conv.id)
        out["id"] = conv.id
        with _MU:
            if not _JOBS[out["job"]]["id"]:
                _JOBS[out["job"]]["id"] = conv.id
        if rid:
            with _MU:
                if len(_STARTED) > 512:
                    _STARTED.clear()
                _STARTED[rid] = dict(out)
        handler._json(status, out)
        return True
    if path == "/api/agents/chat-places":
        # Settings' numbers for agents joining chats by themselves: {"start"? , "most"?}.
        from harness.haskap_agents import places

        try:
            got = places.save_settings(body.get("start"), body.get("most"))
        except ValueError:
            handler._json(400, {"ok": False, "error": tr(
                "A chat has {fewest} to {most} places.", fewest=places.FEWEST,
                most=places.CEILING)})
            return True
        except OSError:
            handler._json(500, {"ok": False, "error": tr("Your settings could not be saved.")})
            return True
        handler._json(200, {"ok": True, **got})
        return True
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/color$", path)
    if m:
        # An agent's color in its View agent: {"color": a key of colors.PALETTE}.
        from harness.haskap_agents import colors

        try:
            colors.set_color(m.group(1), str(body.get("color") or ""))
        except ValueError:
            handler._json(400, {"ok": False, "error": tr("Choose one of the colors.")})
            return True
        except OSError:
            handler._json(500, {"ok": False, "error": tr("Your settings could not be saved.")})
            return True
        handler._json(200, {"ok": True, "color": colors.color_of(m.group(1))})
        return True
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/handle$", path)
    if m:
        # An agent's @ name in its View agent: {"handle": "" for its name's own}.
        from harness.haskap_agents import handles

        try:
            got = handles.save(m.group(1), str(body.get("handle") or ""))
        except handles.HandleRefused as exc:
            handler._json(400, {"ok": False, "error": str(exc)})
            return True
        except KeyError:
            handler._json(404, {"ok": False, "error": tr("There is no such agent.")})
            return True
        except OSError:
            handler._json(500, {"ok": False, "error": tr("Your agent could not be saved.")})
            return True
        # (The composer's @ list reads its agents again: page/composer.js.)
        handler._json(200, {"ok": True, "handle": got, "handle_set": handles.is_set(m.group(1))})
        return True
    m = re.match(r"^/api/agents/([A-Za-z0-9][A-Za-z0-9_.-]{0,80})/roster$", path)
    if m:
        # An agent's roster of models, edited on its View agent (page/myagents.js):
        # {"models": [{route, model}]} in order (harness.haskap_agents.spread.save_roster);
        # {"default": true} puts a built-in guest's back to its default, which follows what is
        # connected.
        from harness.haskap_agents import spread

        try:
            spread.save_roster(m.group(1), None if body.get("default") is True
                               else body.get("models"))
        except spread.RosterRefused as exc:
            handler._json(400, {"ok": False, "error": str(exc)})
            return True
        handler._json(200, {"ok": True, "roster": spread.roster_view(m.group(1)),
                            "follows_default": spread.follows_default(m.group(1))})
        return True
    m = re.match(r"^/api/agents/c/([^/]+)/(say|answer|invite|dismiss|retry|approve-more|stop|"
                 r"retry-guest|save-agent|place|spread|survey|survey-reject|library-remove|allow|agent-answer|"
                 r"new-chat|places|chat-spread|schedule)$", path)
    if not m:
        return False
    cid, action = m.groups()
    if not _ID.match(cid):
        handler._json(404, {"error": tr("no such conversation")})
        return True
    if action == "library-remove":
        # A Library item the person removes from the conversation's next run (allowed while
        # Haskap answers: it changes only what the next run is given).
        try:
            handler._json(200, planner.remove_library(cid, text("item")))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
        return True
    if action == "stop":
        from harness.haskap_agents import conversation

        status, v = view(cid)
        if status != 200:
            handler._json(status, v)
            return True
        with _MU:
            starting = cid in _STARTING
        if not conversation.request_stop(cid, starting=starting):
            handler._json(409, {"error": tr("No turn is running in this conversation."),
                                "kind": "not_running"})
            return True
        handler._json(202, {"stopping": True})
        return True
    if action == "dismiss":
        # Remove, under In this chat: taken while agents speak (one speaking is stopped first, then it
        # leaves), never in the chat but for the quiet line of a leave.
        try:
            groupchat.dismiss_now(cid, text("guest"), why="removed")
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        handler._json(*view(cid))
        return True
    if action in ("places", "chat-spread"):
        # The In this chat panel's switches and its places: taken while anyone speaks too, since
        # they decide only what happens next.
        try:
            groupchat.set_chat(cid, **({"spread_on": body.get("on")} if action == "chat-spread" else
                                       {"is_open": body.get("open"), "seats": body.get("places")}))
        except ValueError:
            handler._json(400, {"error": tr("That is not something this chat can be set to.")})
            return True
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        handler._json(*view(cid))
        return True
    if action == "invite" and body.get("suggested") is True and body.get("yes") is False:
        # Not now, on the card of an agent that would like to join: only the card changes.
        try:
            groupchat.take_suggestion(cid, text("guest"), yes=False)
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        handler._json(*view(cid))
        return True
    if action == "schedule":
        # The person's answer to a schedule Haskap proposed: {"schedule": its id, "yes": bool,
        # "confirmed": what its card had them read and confirm, {entry: its words}}.
        from harness.haskap_agents import schedule_workflow

        try:
            schedule_workflow.answer(cid, text("schedule"), body.get("yes") is True,
                                     body.get("confirmed"))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        handler._json(200, {"ok": True})
        return True
    if action == "new-chat" and body.get("start") is True:
        # The chat Haskap suggested, started: allowed while Haskap answers here, since it is
        # another conversation's turn that begins.
        from harness.haskap_agents import new_chat

        try:
            new = new_chat.start(cid, text("suggestion"))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True

        # Its first turn, given what this chat's finished runs verified of the project.
        def begin() -> dict:
            from harness import memory
            from harness.ui import host_runs

            project = new.doc.get("project") or {}
            if project.get("path"):
                memory.sync(project["path"], host_runs.root_of(handler.state))
            return groupchat.follow_invites(new.id, planner.first_turn(new))

        _background(begin, cid=new.id)
        handler._json(202, {"accepted": True, "id": new.id})
        return True
    if action == "say" and _crew_say(handler, cid, text("text"), body):
        return True
    busy = _busy(cid)
    if busy is not None and action in ("say", "agent-answer") and _agents_speaking(cid):
        # The person goes first: a message sent while an agent (not Haskap) speaks or waits for
        # the floor stops that reply, and the agents answer the new message instead (an answer
        # to an agent's question is such a message).
        busy = None
    if busy is not None:
        handler._json(*busy)
        return True
    if action == "agent-answer":
        # The person's answer to a question an agent asked (its ask_you): {"id", "choice" (an
        # option's index, or null), "answer" (their own words)}.
        qid, words = text("id"), text("answer")
        status, v = view(cid)
        q = next((x for x in (v.get("agent_questions") or []) if x.get("id") == qid), None)
        if q is None or q.get("answer") is not None:
            handler._json(400, {"error": tr("There is nothing to answer here."), "kind": "agent"})
            return True
        choice = body.get("choice")
        choice = choice if isinstance(choice, int) and not isinstance(choice, bool) else None
        if choice is None and not words:
            handler._json(400, {"error": tr("Choose one of the options.")})
            return True
        _background(lambda: groupchat.answer_agent(cid, qid, choice, words), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "new-chat":
        # Kept in this chat: said as the person's own message, which Haskap then acts on.
        from harness.haskap_agents import floor, new_chat

        try:
            title = new_chat.keep(cid, text("suggestion"))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
            return True
        # (Haskap's title: an @all in it asks no one.)
        words = tr("Keep “{title}” in this chat.", title=floor.not_everyone(title))
        _background(lambda: groupchat.post(cid, words, answers=False), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "allow":
        # An agent asked to speak (or Haskap to reply to the agents): {"ask": its id, "yes": bool}.
        ask = text("ask")
        status, v = view(cid)
        found = next((m.get("asks") for m in v.get("messages") or []
                      if (m.get("asks") or {}).get("id") == ask), None)
        if found is None or found.get("answer") is not None or not isinstance(body.get("yes"), bool):
            handler._json(400, {"error": tr("There is nothing to answer here."), "kind": "agent"})
            return True
        yes = body["yes"]
        _background(lambda: groupchat.allow(cid, ask, yes), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "retry-guest":
        card = text("card")
        status, v = view(cid)
        found = next((c for c in v.get("cards") or [] if c.get("id") == card), None)
        if found is None or not found.get("failed") or found.get("retried"):
            handler._json(400, {"error": tr("There is no guest's turn to retry here."),
                                "kind": "agent"})
            return True
        _background(lambda: groupchat.retry(cid, card), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action in ("retry", "approve-more"):
        status, v = view(cid)
        stop = v.get("stop") or {}
        if not stop.get("prompt") or (action == "approve-more" and stop.get("kind") not in (
                "planning_requests", "planning_spend")):
            handler._json(400, {"error": tr("There is no stopped turn to retry here.") if
                                action == "retry" else
                                tr("This conversation is not paused at its model requests."),
                                "kind": "agent"})
            return True
        fn = planner.retry if action == "retry" else planner.approve_more
        _background(lambda: fn(cid), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "say":
        said, spoken = text("text"), body.get("spoken") is True
        if not said:
            handler._json(400, {"error": tr("Say something.")})
            return True
        files, err = start_from(handler.state, {
            "attachments": body.get("attachments") or [],
            "acknowledge_partial": body.get("acknowledge_partial") or []})
        if err is not None:
            handler._json(*err)
            return True
        library, err = library_from(body)
        if err is not None:
            handler._json(*err)
            return True
        refused = removed_guest_in(said)
        if refused:
            handler._json(409, {"error": refused, "kind": "agent"})
            return True
        if files:
            from harness.documents import attachments

            # Sent once: the files are this conversation's now.
            attachments.bind(handler.state.tickets_root, files["recs"], cid, str(time.time()))
        if library:
            # Items from the person's Library: held for the conversation's next run.
            try:
                planner.add_library(cid, library)
            except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
                handler._json(*_error(exc))
                return True
        _background(lambda: groupchat.post(cid, said, spoken=spoken, files=files,
                                           answers=body.get("answers") is not False), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "answer":
        choice = body.get("choice")
        if not isinstance(choice, int) or isinstance(choice, bool):
            handler._json(400, {"error": tr("Choose one of the options.")})
            return True
        note = text("note")
        _background(lambda: planner.answer(cid, choice, note), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action in ("survey", "survey-reject"):
        status, v = view(cid)
        s = (v.get("surveys") or [None])[-1] if status == 200 else None
        if not isinstance(s, dict) or s.get("answers") is not None or s.get("rejected"):
            handler._json(400, {"error": tr("No questions are waiting for answers."),
                                "kind": "agent"})
            return True
        if action == "survey":
            answers = body.get("answers")
            if not isinstance(answers, list) or len(answers) != len(s["questions"]) or not all(
                    isinstance(a, dict) and ((isinstance(a.get("choice"), int)
                                              and not isinstance(a.get("choice"), bool))
                                             or str(a.get("other") or "").strip())
                    for a in answers):
                handler._json(400, {"error": tr("Answer every question: one of its options, "
                                                "or your own words.")})
                return True
            _background(lambda: groupchat.answer_survey(cid, answers), cid=cid)
        else:
            _background(lambda: groupchat.reject_survey(cid), cid=cid)
        handler._json(202, {"accepted": True})
        return True
    if action == "place":
        # A step of the plan, with its route, moved to another machine: {"version", "step",
        # "machine" (its id, or "local")}.
        n, version = body.get("step"), body.get("version")
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in (n, version)):
            handler._json(400, {"error": tr("Choose a step of the plan.")})
            return True
        try:
            handler._json(200, planner.move_step(cid, version, n, text("machine") or "local"))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
        return True
    if action == "spread":
        # Spread models for this plan, on or off: {"version", "on"}.
        version, on = body.get("version"), body.get("on")
        if not isinstance(version, int) or isinstance(version, bool) or not isinstance(on, bool):
            handler._json(400, {"error": tr("Say whether Spread models is on.")})
            return True
        try:
            handler._json(200, planner.spread_plan(cid, version, on))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
        return True
    if action == "save-agent":
        version = body.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            handler._json(400, {"error": tr("Say which version of the agent you read.")})
            return True
        try:
            handler._json(200, planner.save_agent(cid, version))
        except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
            handler._json(*_error(exc))
        return True
    try:
        refused = removed_guest_in("/invite " + text("guest"))
        if refused:
            handler._json(409, {"error": refused, "kind": "agent"})
            return True
        if body.get("suggested") is True:
            # The card of an agent Haskap suggested, or of one that would like to join, answered
            # (groupchat.take_suggestion).
            _background(lambda: groupchat.take_suggestion(cid, text("guest")), cid=cid)
            handler._json(202, {"accepted": True})
            return True
        groupchat.invite(cid, text("guest"), connection=text("connection"))
    except Exception as exc:  # noqa: BLE001 - mapped by _error, re-raised when not ours
        handler._json(*_error(exc))
        return True
    handler._json(*view(cid))
    return True
