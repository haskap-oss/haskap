# harness/ui/host_runs.py
# Purpose: Host runs and their page. No page starts a run here: Haskap starts every run from its
#   conversation (harness.ui.plan_runs: a plan's Start run, which goes through launch). What
#   Haskap's own agents start with one entry (a cited report: harness.haskap_agents.
#   research; an installed entry's service and extras: harness.ui.entry_setup_routes) goes
#   through start, held to the same checks as a plan (start_form: installed, a connection it
#   works on, where it runs, a required sign-in with its vendor, the person's own confirmation
#   of a dual-use entry, the accounts its task needs): the run itself is a one-step host
#   workflow (the entry's entry point, then Haskap's checks, then the person's approval as the
#   approval mode decides) started through `harness host run`. And every host run's page: its
#   state, its events in words, the person's decision (`harness host resume --decision`),
#   pause, resume and stop, and publishing an approved change to GitHub step by step, each only
#   when the person asks. A run on the project is given the project's memory as notes in the
#   form its entry reads (harness.memory.notes_for, harness.entries.step), unless the person
#   chose not to use memory for it.
# Used by: harness.ui.entries_routes (the paths below, after the owner's session and the
#   same-site rule were checked), which also finds a host run's folder here for the Results
#   viewers (run_dir); harness.ui.plan_runs (a plan's run is started by launch and has the same
#   page); harness.haskap_agents.research and harness.ui.entry_setup_routes (start);
#   harness/ui/page/entry_run.js and page/conversation_run.js.
#
# Everything a run does is done by the LangGraph host (harness.host): this module only writes
# the workflow it runs, copies the person's documents, starts and stops `harness host`
# processes and reads the run's folder (harness.host.runs.describe, its audit log). The run's
# folder is the host's (harness.host.cli.runs_root, or UIState.host_runs_root when set); what
# this window keeps of a start (the workflow file, the documents, the process's output) is in
# <host runs folder>/.ui/<run id>/, which the host's listing does not read.
#
# (No path starts a run: start() is called in-process by Haskap's own agents, which also give
#  "purpose": "service" (an entry's long-lived service, harness.entries.services), "setup"
#  (a setup step its page shows as an install, ending without a decision) or "agent" (an
#  agent's own tool, which it reports on in the chat: a cited report).)
# GET  /api/entry-runs                    the host runs, newest first (each with its "purpose":
#                                           "" for a run the person started, else what Haskap
#                                           started it for in the background, and what it waits
#                                           on: questions and browser approvals)
# GET  /api/entry-runs/<id>               one run's page
# POST /api/entry-runs/ahead              one may be started soon: what it needs is loaded
# POST /api/entry-runs/<id>/decide {decision, note}             approve, revise or reject
# POST /api/entry-runs/<id>/pause         pause before its next step
# POST /api/entry-runs/<id>/resume {max_usd, compute}           resume a paused or stopped run,
#                                           its steps still to run on this computer or on a
#                                           machine every one of them can run on
#                                           (`harness host resume --machine`)
# POST /api/entry-runs/<id>/stop          end the process running it
# POST /api/entry-runs/<id>/answer {id, choice, answer}         answer a question its entry
#                                           asked you (harness.entries.ask_person)
# GET  /api/entry-runs/<id>/publish       where publishing its approved change to GitHub
#                                           stands, with the pull request as GitHub
#                                           reports it now (?method= for a merge's checks)
# GET  /api/entry-runs/<id>/live?after=  its live signals since the cursor given
#                                           (harness.entries.signals.stream); ?want=newest: the
#                                           last of them first; ?before=: those before them;
#                                           ?want=notes: what a conversation's notes are made of
# POST /api/entry-runs/<id>/site {node}  the address the page a step built is shown at (harness.ui.site_view)
# GET  /api/entry-runs/<id>/deliverables  its deliverables by entry (harness.host.deliverables)
# GET  /api/entry-runs/<id>/change        its code change as a diff, from what the run recorded
#                                           (harness.host.deliverables.change_of)
# GET  /api/entry-runs/<id>/graph[?version=n]  its workflow as a live graph (harness.ui.plan_graph), each
#                                           step's state and what it is doing now, and what
#                                           each step shows when clicked (harness.ui.step_details)
# GET  /api/entry-runs/<id>/back?step=&visit=    what going back to a step would keep and do again
# POST /api/entry-runs/<id>/back {step, visit, note, model}   goes back to it, in a new run of its own
#                                           (harness.ui.go_back)
# POST /api/entry-runs/<id>/propose {kind (agent | machine | model), handle, step, machine, model,
#                                     text}   a proposal to change the run (harness.ui.run_changes):
#                                           put an agent in after a step, or move a step that has
#                                           not run to another machine or model
# POST /api/entry-runs/<id>/proposal {id, decision: approve | not_now}   the person's answer
# POST /api/entry-runs/<id>/steer {text, step}   a note for a running step's next model request
# POST /api/entry-runs/<id>/hold {step, on}      hold one running step, or let it go on
# POST /api/entry-runs/<id>/publish {action, confirm, commit, ...}  one publishing step
#                                           the person asked for (harness.host.publish):
#                                           push, open_pr, mark_ready or merge

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.platform import native
from harness.record.jsonl import MAX_ARTIFACT
from harness.runtime import file_lock, language
from harness.ui.words import (
    _WORDS,
    N_,
    said_error_text,
    saying,
    saying_text,
    tr,
    tr_known,
    tr_n,
)

# A host run id this page accepts: never a dot first (no "." or ".." folder).
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# Where this window keeps what it started, under the host runs folder.
UI_DIR = ".ui"
# Limits of a start request.
MAX_TASK = 20000
MAX_NOTE = 4000
MAX_DOCUMENTS = 20
MAX_USD = 1000.0
DEFAULT_USD = 5.0
# What a run Haskap starts in the background is for (started.json "purpose"): an entry's
# long-lived service, its due scheduled jobs, or a setup step its page shows as an install.
BACKGROUND = ("service", "scheduled", "setup")
# A run an agent starts as its own tool ("agent": the Researcher's GPT Researcher), which the
# agent reports on in the chat itself: started as a person's run is, its end not notified.
AGENT_PURPOSE = "agent"
# The model given to the host for an entry that calls no model: the host admits every step
# on the run's allowance by a priced model, and such an entry has no way out to use it.
NO_MODEL = "anthropic/claude-haiku-4-5"
# The file of a run's folder here that says which of its steps' tasks are the person's own words (launch).
ASKED = "asked.json"
# The rounds the person may ask for changes before the run ends.
REVISIONS = 3
# The events shown on a run's page, at most.
MAX_EVENTS = 300

# Processes this window started, by run id: (the process, what it does).
_PROCS: dict[str, tuple[subprocess.Popen, str]] = {}
# Start requests already answered: request id -> run id.
_REQUESTS: dict[str, str] = {}
# (run id, kind) of processes being started right now (between _spawn's check and _PROCS).
_STARTING: set[tuple[str, str]] = set()
_LOCK = threading.Lock()


# Raised by _spawn when run_id already has a live process of this window.
class AlreadyRunning(RuntimeError):
    pass


# ------------------------------------------------------------------ places

# Returns: The folder host runs are kept in: UIState.host_runs_root when set (tests), else the
#   host's own (harness.host.cli.runs_root).
def root_of(state) -> Path:
    given = getattr(state, "host_runs_root", None)
    if given:
        return Path(given)
    from harness.host import cli

    return cli.runs_root()


# Returns: The folder of host run run_id, or None for an id that is not one or no such run.
def run_dir(state, run_id: str) -> Path | None:
    if not RUN_ID.match(run_id or ""):
        return None
    root = root_of(state)
    d = root / run_id
    if d.is_symlink() or not d.is_dir():
        return None
    from harness.host import runs

    return d if runs.describe(d) is not None else None


# Returns: What this window keeps of run run_id's start.
def _ui_dir(state, run_id: str) -> Path:
    return root_of(state) / UI_DIR / run_id


# Returns: The JSON at path, or None.
def _read(path: Path):
    from harness.host import run_files

    return run_files.read_json(path)


# Writes data as JSON at path, making its folder: through the host's own writer
# (harness.host.run_files.write_json: a temporary file, fsync, rename); this module writes no file.
def _write(path: Path, data) -> None:
    from harness.host import run_files

    run_files.write_json(Path(path), data)


# ------------------------------------------------------------------ the start form

# Returns: The catalog entry entry_id, or (status, error) when it cannot be read or is not one.
def _entry(entry_id: str):
    from harness.custom_entries import registry as custom_registry
    from harness.ui import entries_routes

    good, bad = entries_routes._entries()
    # (One of the person's custom entries, as it may be used now.)
    custom_registry.add_to(good, bad, [entry_id])
    if entry_id in bad:
        return None, _both(422, saying("This entry could not be read: {why}",
                                       why=bad[entry_id][:300]))
    e = good.get(entry_id)
    if e is None:
        return None, _both(404, saying("There is no such entry in the catalog."))
    return e, None


# Returns: Whether entry point p makes a code change (a files or candidate output).
def _code(p) -> bool:
    return any(o.kind in ("files", "candidate") for o in p.outputs)


# Returns: The name of entry point p's input of documents (a files input other than its input
#   of files from the person's Library, manifest.LIBRARY_INPUT), or "".
def _documents_input(p) -> str:
    from harness.entries.manifest import LIBRARY_INPUT

    return next((i.name for i in p.inputs if i.kind == "files" and i.name != LIBRARY_INPUT), "")


# Returns: Every connected model entry e works on here: [{"ref" ("route/model"), "route",
#   "route_name", "model", "connection", "works", "why"}], connections Haskap cannot use now
#   left out; [] when none (or the settings cannot be read).
def connections_for(m) -> list[dict]:
    from harness import providers
    from harness.entries import support
    from harness.ui import entries_routes

    try:
        from harness.providers import accounts, availability

        routes = accounts.routes()
    except Exception:  # noqa: BLE001 - unreadable settings: nothing is offered
        return []
    out = []
    for rid, r in routes.items():
        try:
            ok = bool(availability.connection_status(r).get("available"))
            models = availability.route_models(rid) if ok else []
        except Exception:  # noqa: BLE001 - a connection that cannot be read is not offered
            models = []
        if not models:
            continue
        conn = support.connection_of(rid)
        try:
            why = support.refusal(m, conn, "local")
        except ValueError as exc:
            why = str(exc)
        name = getattr(r.adapter, "card_label", "") or getattr(r.adapter, "name", "") or rid
        for ref in models:
            model = providers.split(ref)[1]
            if not model:
                continue
            out.append({"ref": f"{rid}/{model}", "route": rid, "route_name": name,
                        "model": model, "connection": conn,
                        "connection_name": tr_known(entries_routes.CONNECTION_WORDS.get(conn,
                                                                                        conn)),
                        # (The support rules' reason, in the person's language.)
                        "works": not why, "why": language.shown(why)})
    return out


# Returns: The project the UI works on (its target), as {"path", "name"}, or None.
def _project(state) -> dict | None:
    try:
        p = state.target_path()
    except Exception:  # noqa: BLE001 - no target is no project
        p = None
    if p is None or not Path(p).is_dir():
        return None
    return {"path": str(Path(p).resolve()), "name": Path(p).name}


# Returns: The test command the project at path has, as a run started from this window on it
#   is given (Haskap's checks of its code change): the one chosen with the project when path is the window's project (its test command override, from
#   the project picker or a conversation's verification), else the runner the project's own
#   files name (harness.checks.environment.detect_test_command, source "detected"); "" when it
#   has none (then no command is given, as before).
def project_test_command(state, path: str) -> str:
    if not path or not Path(path).is_dir():
        return ""
    try:
        current = state.target_path()
    except Exception:  # noqa: BLE001 - no target is no override
        current = None
    lock = getattr(state, "_lock", None)
    if lock is not None:
        with lock:
            override = str(getattr(state, "test_command_override", "") or "").strip()
    else:
        override = str(getattr(state, "test_command_override", "") or "").strip()
    if override and current is not None and Path(current).resolve() == Path(path).resolve():
        return override
    from harness.checks.environment import detect_test_command

    config = getattr(state, "config", None)
    default = str(getattr(config, "test_command", "") or "")
    try:
        found = detect_test_command(Path(path), default)
    except OSError:
        return ""
    return str(found["command"] or "") if found.get("source") == "detected" else ""


# Returns: What entry point p can work on, in the order offered: [{"id", "name", "text",
#   "available", "why"}]: "documents" (files you attach, when it takes some), "project" (the
#   UI's project, when it reads or changes files), "nothing" (a folder of its own, when it
#   makes no code change).
def works_on_options(m, p, project: dict | None) -> list[dict]:
    out = []
    if _documents_input(p):
        out.append({"id": "documents", "name": "Documents you attach",
                    "text": "Copied into its working folder; your files are never changed.",
                    "available": True, "why": ""})
    from harness.entries.manifest import workspace_of

    if workspace_of(m, p) != "none":
        out.append({"id": "project", "name": (f"Your project ({project['name']})" if project
                                               else "Your project"),
                    "text": ("It works on a copy. A change it makes is put on a branch of your "
                             "project only after Haskap's checks pass and you approve."
                             if _code(p) else "It reads a copy; your project is never changed."),
                    "available": project is not None,
                    "why": "" if project else "Choose a project first (the project picker at "
                                              "the top)."})
    if not _code(p) or workspace_of(m, p) == "none":
        out.append({"id": "nothing", "name": "Nothing else", "available": True, "why": "",
                    "text": "Only your task: it works in an empty folder of its own."})
    return out


# Returns: (status, what a start of the entry may use, as start checks it; no page reads it):
#   {"entry", "name", "installed", "install_command", "needs_model", "entry_points": [{"id",
#   "summary", "task" ("required" | "optional" | "none"), "documents" (its documents input or
#   ""), "code", "works_on": [option]}], "connections": [model], "second_connection" (whether
#   it may also be given a second connection: an orchestrator whose agents may come from two
#   model families), "compute": [{"id", "name",
#   "startable", "why"}], "max_usd", "approval" (the mode in words), "blockers": [why it
#   cannot start now: not installed, no connection, nowhere to run, a required sign-in with
#   its vendor not done (harness.entries.vendor_signins.blocker)], "confirm" (what the person
#   must confirm for this run of a dual-use entry, or ""), "accounts_missing" (the accounts
#   it needs for its main work that are not connected), "accounts_optional"}. ``background``:
#   for a run Haskap starts in the background (a service, a setup step), whose entry points
#   only then are offered; every other check is the same. ``on``: the project a chat is about, in
#   place of the UI's.
def start_form(state, entry_id: str, background: bool = False, on: Path | None = None
               ) -> tuple[int, dict]:
    from harness.ui import entries_routes

    e, err = _entry(entry_id)
    if err:
        return err
    m = e.manifest
    card = entries_routes.card(e)
    project = {"path": str(on.resolve()), "name": on.name} if on is not None and on.is_dir() \
        else _project(state)
    points = []
    for p in m.entry_points:
        # Its service, its scheduled jobs and its setup steps are Haskap's to start in the
        # background (harness.entries.services, schedules, setup), never a plan's step or a
        # person's start.
        if not background and background_point(p):
            continue
        task = next((i for i in p.inputs if i.kind == "task"), None)
        points.append({"id": p.id, "summary": p.summary,
                       "task": "none" if task is None else "required" if task.required
                       else "optional",
                       "documents": _documents_input(p), "code": _code(p),
                       "works_on": works_on_options(m, p, project)})
    needs_model = card["needs_model"]
    conns = connections_for(m) if needs_model else []
    compute = []
    for c in entries_routes.compute_of(m):
        why = c.get("why") or ""
        # This computer, or a machine the support rules allow (the host run carries
        # it to every entry step: `harness host run --machine`).
        compute.append({"id": c["id"], "kind": c["kind"], "name": c["name"],
                        "startable": c["kind"] in ("this_pc", "machine")
                        and bool(c.get("available")),
                        "why": why, "note": c.get("note", "")})
    # (Each a saying: shown in the person's language here, and in a crew's host's as its
    # member's Haskap refuses a step: harness.crews.runs.)
    found = []
    if not card["installed"]:
        found.append(saying("{name} isn't installed on this computer: install it from its card "
                            "in the Catalog.", name=m.name))
    from harness.entries.manifest import calls_model

    if needs_model and not any(c["works"] for c in conns) \
            and all(calls_model(m, p["id"]) for p in points):
        found.append(saying("None of your connections can run it now: connect one it works on "
                            "in Settings, Models."))
    if not any(c["startable"] for c in compute):
        found.append(saying("It cannot run on this computer."))
    from harness.entries import vendor_signins

    signin = vendor_signins.blocker_saying(e)
    if signin:
        found.append(signin)
    needed, optional = _accounts_missing(m.id)
    if needed:
        found.append(saying("Connect {accounts} first.", accounts=", ".join(
            a["name"] for x in needed for a in x["accounts"])))
    blockers = [saying_text(x) for x in found]
    try:
        from harness.runtime import approval_settings

        mode = approval_settings.current()["mode"]
        approval = approval_settings.mode_words(mode)
    except Exception:  # noqa: BLE001 - the host applies the mode itself; this is only words
        approval = ""
    return 200, {"entry": m.id, "name": m.name, "installed": card["installed"],
                 "install_command": card["install_command"], "needs_model": needs_model,
                 "entry_points": points, "connections": conns,
                 "second_connection": bool(needs_model and m.models is not None
                                           and m.models.max_connections > 1),
                 "compute": compute,
                 "project": project, "max_usd": DEFAULT_USD, "max_usd_limit": MAX_USD,
                 "approval": approval, "risk": card["risk"], "blockers": blockers,
                 "blocker_sayings": found,
                 "memory": memory_of_start(state, project), "web_search": web_search_of(m),
                 "confirm": " ".join(m.risk.confirm.split()),
                 "accounts_missing": needed, "accounts_optional": optional}


# Returns: Whether entry point ``p`` is one only Haskap starts, in the background: a service, a
#   scheduled entry point, or a setup step (its Python extras).
def background_point(p) -> bool:
    from harness.entries import setup

    return setup.background_point(p)


# Returns: (the entry's accounts it needs for its main work that the person has not connected,
#   the optional ones not connected), each as harness.ui.plan_runs.accounts_missing gives them.
def _accounts_missing(entry_id: str) -> tuple[list[dict], list[dict]]:
    from harness.ui import plan_runs

    return (plan_runs.accounts_missing([entry_id]),
            plan_runs.accounts_missing([entry_id], required=False))


# Returns: What an entry's start form says of web search through Haskap for manifest ``m``:
#   {"offered" (it, or a skill pack's host, uses Haskap's search or fetch), "searches" (None:
#   a run's searches have no limit, each is recorded), "pages" (the same, of the pages it has
#   Haskap open)}. A run started with it turned off gets neither
#   (`harness host run --no-search`).
def web_search_of(m) -> dict:
    from harness.entries import registry, search_service

    nets = [m.network]
    if m.pack is not None:
        nets += [h.manifest.network for h in (registry.get(x) for x in m.pack.hosts) if h]
    offered = any("haskap" in (n.search, n.fetch) for n in nets)
    return {"offered": offered, "searches": search_service.run_limit(),
            "pages": search_service.run_limit(),
            # The key a search of its run would bill, with its price ("" when none).
            "bills": search_bills([m]) if offered else ""}


# Returns: What a run of the entries ``manifests`` that search through Haskap would bill for a web
#   search ("web search bills your OpenAI API key, $10 per 1,000 searches, plus tokens"), or "".
def search_bills(manifests) -> str:
    from harness.entries import registry, search_service

    def searches(m) -> bool:
        nets = [m.network]
        if m.pack is not None:
            nets += [h.manifest.network for h in (registry.get(x) for x in m.pack.hosts) if h]
        return any(n.search == "haskap" for n in nets)

    try:
        if not any(searches(m) for m in manifests):
            return ""
        w = search_service.ways()
    except Exception:  # noqa: BLE001 - only words: the search itself is decided as it is sent
        return ""
    k = w["using"] if w["bills"] else None
    return f"web search bills your {k['name']} key, {k['words']}" if k else ""


# Returns: What an entry's start form says of project memory for ``project`` (the UI's
#   project): {"available" (memory is on for it), "facts" (how many current facts it has),
#   "form" (how a host agent is given them: "notes file"; any other entry: "task")}.
def memory_of_start(state, project: dict | None) -> dict:
    if not project:
        return {"available": False, "facts": 0}
    try:
        from harness import memory

        memory.sync(project["path"], root_of(state))
        n = len(memory.current(project["path"]))
    except Exception:  # noqa: BLE001 - memory that cannot be read gives nothing, never a stop
        return {"available": False, "facts": 0}
    return {"available": memory.settings.is_on(memory.project_key(project["path"])),
            "facts": n}


# ------------------------------------------------------------------ starting a run

# Returns: The one-step host workflow (haskap-host/1) for entry m's entry point p: the entry
#   (in the run's copy when it has one, else in a folder of its own), then Haskap's checks of
#   what it made, then the person's decision (as the approval mode decides); asking for changes
#   runs it again with the person's note, at most REVISIONS times.
#   ``given``: what its named inputs are in the run's copy (workflow.EntryNode.given).
def workflow_of(m, p, task: str, *, shared: bool, model: str, notes: str = "",
                background: bool = False, given: dict | None = None) -> dict:
    code = _code(p) and shared
    if background:
        return _background_workflow(m, p, task, model, shared=shared, given=given)
    run = {"id": "run", "type": "entry", "label": m.name, "entry": m.id, "entry_point": p.id,
           "task": task, "inputs": ["approve"], "workspace": "shared" if shared else "own"}
    if given:
        run["given"] = given
    if notes:
        # Project notes from Haskap's memory, in the form the entry reads (never in the
        # working copy: harness.entries.step).
        run["notes"] = notes
    if model:
        run["model"] = model
    nodes = [run,
             {"id": "check", "type": "check", "label": "Haskap's checks", "of": ["run"],
              "kinds": ["files"] if code else []},
             {"id": "approve", "type": "person", "label": "Your decision", "of": ["run"],
              # (Kept in English in the run's workflow; shown in the person's language:
              # question_words.)
              "question": ("Approve the change?" if code
                           else f"Keep what {m.name} made?")},
             {"id": "blocked", "type": "end", "outcome": "external_blocker",
              "detail": f"{m.name} could not finish: it failed or was stopped."},
             {"id": "not-passed", "type": "end", "outcome": "external_blocker",
              "detail": "Haskap's checks of what it made did not pass."},
             {"id": "rejected", "type": "end", "outcome": "target_unmet",
              "detail": "You rejected it, or still asked for changes when the rounds were "
                        "used up."}]
    edges = [{"from": "run", "to": "check", "when": ["completed"]},
             {"from": "run", "to": "blocked"},
             {"from": "check", "to": "approve", "when": ["passed"]},
             {"from": "check", "to": "not-passed"},
             {"from": "approve", "to": "end", "when": ["accept"]},
             {"from": "approve", "to": "run", "when": ["revise"], "max": REVISIONS},
             {"from": "approve", "to": "rejected"}]
    return {"format": "haskap-host/1", "name": f"{m.name}: {p.id}",
            "description": f"{m.name} ({p.id}) started from its catalog page.",
            "start": "run", "max_steps": 4 * (REVISIONS + 2), "nodes": nodes, "edges": edges}


# Returns: The host workflow of a run Haskap starts in the background for entry m (entry point
#   p): its long-lived service, its due scheduled jobs, or a setup step its page shows as an
#   install (Python extras from its own lock). The entry in a folder of its own, under every
#   control of a run (its jail, its grant and spending limit, Haskap's check before each
#   command, what always asks waiting for the person, its way out, its Activity), then the
#   end, with its report kept in the run's folder. No "Keep what it made?" step: what such a
#   run does happens while it runs (it answers, its jobs run, the extra is installed into the
#   home Haskap keeps for it), so a decision afterwards would keep nothing, and asked at every
#   tick of its jobs it would wait unseen. Likewise what an agent has a custom entry do as its
#   tool (harness.haskap_agents.entry_tools), on a copy of the files it named (``shared``).
def _background_workflow(m, p, task: str, model: str, *, shared: bool = False,
                         given: dict | None = None) -> dict:
    run = {"id": "run", "type": "entry", "label": m.name, "entry": m.id, "entry_point": p.id,
           "task": task, "workspace": "shared" if shared else "own"}
    if given:
        run["given"] = given
    if model:
        run["model"] = model
    return {"format": "haskap-host/1", "name": f"{m.name}: {p.id}",
            "description": f"{m.name} ({p.id}) started by Haskap in the background.",
            "start": "run", "max_steps": 2,
            "nodes": [run, {"id": "blocked", "type": "end", "outcome": "external_blocker",
                            "detail": f"{m.name} ({p.id}) failed or was stopped."}],
            "edges": [{"from": "run", "to": "end", "when": ["completed"]},
                      {"from": "run", "to": "blocked"}]}


# Copies the attachments att_ids into dest, each as <id>/<its name>, by the attachments'
# own module (harness.documents.attachments.view_folder, which links or copies them); the host
# then makes the run's copy of dest.
# Returns: the attachments' names.
# Errors: ValueError for an attachment that is not one, is a picture or is still being read.
def copy_documents(state, att_ids: list[str], dest: Path) -> list[str]:
    from harness.documents import attachments

    names = []
    for att_id in dict.fromkeys(att_ids):
        try:
            rec = attachments.load(state.tickets_root, att_id)
        except attachments.AttachmentError as exc:
            raise ValueError(f"A document could not be found ({exc}); attach it again.") from exc
        if rec.get("kind") == "image":
            raise ValueError(f"{rec.get('name')} is a picture; pictures cannot be given as "
                             "documents yet.")
        if rec.get("state") not in ("ready", "partial"):
            raise ValueError(f"{rec.get('name')} is still being read, or could not be read: "
                             "start again when it is ready, or remove it.")
        names.append(str(rec.get("name") or att_id))
    if attachments.view_folder(state.tickets_root, list(dict.fromkeys(att_ids)), dest) is None:
        raise ValueError("The documents could not be copied for the run.")
    return names


# Starts argv for run_id with its output (stdout and stderr) appended to the run's output
# file in this window's folder, in a session of its own, and keeps it in _PROCS as kind.
# Returns: The process.
# A second Start, Resume or Decide of a run that arrives while the same action's process still
# runs (a double click, a duplicate POST) starts nothing: AlreadyRunning. Explain is never held.
# Errors: AlreadyRunning.
def _spawn(state, run_id: str, argv: list[str], kind: str) -> subprocess.Popen:
    guarded = kind in _ONCE
    with _LOCK:
        if guarded and ((run_id, kind) in _STARTING or _alive(run_id, kind)):
            raise AlreadyRunning(run_id)
        _STARTING.add((run_id, kind))
    try:
        return _spawn_new(state, run_id, argv, kind)
    finally:
        with _LOCK:
            _STARTING.discard((run_id, kind))


# Actions of which a run has at most one process at a time (_spawn).
_ONCE = frozenset({"start", "resume", "decide"})


# Returns: True when run_id's kept process is of this kind (any kind when None) and still runs.
#   Called with _LOCK held.
def _alive(run_id: str, kind: str | None = None) -> bool:
    held = _PROCS.get(run_id)
    return held is not None and (kind is None or held[1] == kind) and held[0].poll() is None


# Returns: True while the process this window started for run_id (its start, resume or decision)
#   still runs: a run so new that it has not made its folder yet is starting, not missing.
def working(run_id: str) -> bool:
    with _LOCK:
        return _alive(run_id)


# Returns: The folder and environment a process of ``kind`` is started with.
def _where(kind: str) -> dict:
    from harness.custom_entries import registry as custom_registry
    from harness.runtime.run_env import subprocess_env

    how = {"cwd": str(Path.cwd()), "env": subprocess_env()}
    # (A run that began while custom entries were on uses its own to its end, resumed too. With none there it is told
    # nothing, so that it is forked from the same process as those that start: harness.host.forker.)
    if custom_registry.on() or (kind != "start" and custom_registry.entries(hidden=True)):
        how["env"][custom_registry.GOING] = "1"
    return how


# Has what a run needs loaded, and its agent's program checked where that is due, before one is started (POST /api/entry-runs/ahead, when the page shows that one may be:
#   page/run_ahead.js), so that its start does not wait for it.
# Returns: (200, {"ok"}), whether or not there is anything to do.
def ahead(state) -> tuple[int, dict]:
    from harness.host import check_ahead, forker

    if getattr(state, "host_spawn", None) is None:
        forker.ahead(**_where("start"))
        # (It waits until that has loaded.)
        check_ahead.begin()
    return 200, {"ok": True}


# Starts the process for _spawn.
def _spawn_new(state, run_id: str, argv: list[str], kind: str) -> subprocess.Popen:
    from harness.host import forker
    from harness.runtime import child_reaper

    # What it is for, kept in this window's folder for the run (which this makes); its output,
    # 0600 and never through a link, beside it, as UIState.spawn_run keeps a run's.
    _write(_ui_dir(state, run_id) / "action.json", {"kind": kind, "at": time.time()})
    out = _ui_dir(state, run_id) / "output.log"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND | file_lock.NOFOLLOW | file_lock.CLOEXEC,
                 0o600)
    spawn, proc = getattr(state, "host_spawn", None), None
    how = _where(kind)
    try:
        if spawn is None:
            # Beside the runs going on already, sharing what they have loaded (Linux).
            proc = forker.spawn(argv, out=fd, **how)
        if proc is None:
            proc = (spawn or state.popen)(argv, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                                          start_new_session=True, **how)
            child_reaper.watch(proc)
    finally:
        os.close(fd)
    with _LOCK:
        _PROCS[run_id] = (proc, kind)
    return proc


# Returns: The argv of `harness host <args>` with the run's host runs folder.
def _host_argv(state, *args: str) -> list[str]:
    from harness.host import forker

    return [*forker.command("harness.cli", Path.cwd()), "host", *args,
            "--runs-root", str(root_of(state))]


# Returns: True while a process this window started for run_id still runs.
def _busy(run_id: str) -> bool:
    with _LOCK:
        got = _PROCS.get(run_id)
        if any(r == run_id for r, _ in _STARTING):
            return True
    return got is not None and got[0].poll() is None


# Returns: The process running run ``folder`` now (0: none it records).
def pid_of(folder: Path) -> int:
    try:
        return int((_read(Path(folder) / "host" / "live.json") or {}).get("pid") or 0)
    except (TypeError, ValueError):
        return 0


# Waits (briefly) for the process running run run_id to be gone: a run reads as paused a moment
#   before its process ends, and one still there is not resumed. ``pid``: its process as it was
#   recorded, for a run an earlier Haskap started.
# Returns: Whether it is.
def settled(run_id: str, seconds: float = 30.0, *, pid: int = 0) -> bool:
    end = time.monotonic() + seconds
    while _busy(run_id) or (pid and _drives(pid, run_id)):
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)
    return True


# Returns: (a number, "") from value given as the spending limit, or (None, why not).
def _usd(value) -> tuple[float | None, str]:
    if value is None or value == "":
        return DEFAULT_USD, ""
    try:
        usd = float(value)
    except (TypeError, ValueError):
        return None, saying("Give the spending limit as a number of US dollars.")
    if not 0 < usd <= MAX_USD:
        return None, saying("The spending limit must be more than $0 and at most ${most}.",
                            most=f"{MAX_USD:.0f}")
    return usd, ""


# Starts one entry for one of Haskap's own agents (a cited report, an installed
# entry's service or extras); no page reaches it. Held to the same checks as a plan's Start.
# Inputs: body {"task", "entry_point", "model" ("route/model"; none for an entry that calls no
#   model), "works_on" ("documents" | "project" | "nothing"), "documents" (attachment ids),
#   "compute" ("local"), "max_usd", "confirmed" (true: the person confirmed a dual-use entry's
#   risk.confirm for this run), "request_id" (the same request again starts nothing new)};
#   from a chat's agent, or for a scheduled job, also "on" (a Path: the project it is about; what a
#   job changes there waits for the person's decision, as any run's change); from a chat's agent
#   "given" ({input: path in what it works on, or "@files/<path>"}) with "kept" (a Path: the folder of those files), and, for a
#   run that ends with what the entry made and asks for no decision, "quiet", with "files" (a Path:
#   the folder it works on, for "works_on" "files"). Both folders become this run's. A Path never
#   comes from a page, whose bodies are JSON. "protected": the files it may not change, and "from_run" (a scheduled
#   job's): the id of the run it goes on from, whose files it may not change either, nor those the person named for the
#   project since (may_not_change).
# Returns: (202, {"run_id"}), or (400 | 404 | 409 | 422, {"error"}) when refused: nothing has
#   started then.
# Side effects: Writes the workflow and copies the documents into this window's folder for the
#   run, then starts `harness host run` for it.
def start(state, entry_id: str, body: dict) -> tuple[int, dict]:
    if not isinstance(body, dict):
        return _both(400, saying("The request could not be read."))
    request_id = str(body.get("request_id") or "")[:128]
    if repeated(request_id):
        return 202, {"run_id": repeated(request_id), "repeated": True}
    purpose = str(body.get("purpose") or "")
    purpose = purpose if purpose in (*BACKGROUND, AGENT_PURPOSE) else ""
    agents = purpose == AGENT_PURPOSE
    # (A job that goes on from a run works on that run's project: harness.entries.schedules.)
    scheduled = purpose == "scheduled"
    on = body.get("on") if (agents or scheduled) and isinstance(body.get("on"), Path) else None
    files = body.get("files") if agents and isinstance(body.get("files"), Path) else None
    quiet = agents and body.get("quiet") is True
    status, form = start_form(state, entry_id, background=purpose in BACKGROUND, on=on)
    if status != 200:
        return status, form
    e, _err = _entry(entry_id)
    m = e.manifest
    if form["blockers"]:
        return 409, {"error": form["blockers"][0]}
    point_id = str(body.get("entry_point") or m.entry_points[0].id)
    p = next((x for x in m.entry_points if x.id == point_id), None)
    shown = next((x for x in form["entry_points"] if x["id"] == point_id), None)
    if p is None or shown is None:
        return _both(400, saying("{name} has no way of working called “{point}”.", name=m.name,
                                 point=point_id))
    task = body.get("task") if isinstance(body.get("task"), str) else ""
    task = task.strip()
    if len(task) > MAX_TASK:
        return _both(400, saying("The task is longer than {n} characters.", n=MAX_TASK))
    if shown["task"] == "required" and not task:
        return _both(400, saying("Say what you want it to do."))
    # A dual-use entry starts only on the person's own confirmation for this run.
    if form["confirm"] and body.get("confirmed") is not True:
        return _both(409, saying("{name} starts only once you confirm: {confirm}", name=m.name,
                                 confirm=form["confirm"]))
    # An account this task needs (GPT Researcher's "images: modelslab"), said before it starts.
    from harness.ui import plan_runs

    need = plan_runs.task_accounts_missing(e, p.id, task)
    if need:
        return 409, {"error": need[0]["words"]}
    model = ""
    from harness.entries.manifest import calls_model

    if form["needs_model"] and calls_model(m, p):
        model = str(body.get("model") or "")
        pick = next((c for c in form["connections"] if c["ref"] == model), None)
        if pick is None:
            return _both(400, saying("Choose one of your connections."))
        if not pick["works"]:
            return _both(400, saying("{name} does not work on {route}: {why}", name=m.name,
                                     route=pick["route_name"], why=pick["why"]))
    second = str(body.get("second_model") or "")
    if second:
        two = next((c for c in form["connections"] if c["ref"] == second), None)
        if not form.get("second_connection"):
            return _both(400, saying("{name} takes one connection.", name=m.name))
        if two is None or not two["works"]:
            return _both(400, saying("Choose one of your connections it works on as the "
                                     "second."))
        if two["route"] == pick["route"]:
            return _both(400, saying("Choose a second connection other than the first."))
    compute = str(body.get("compute") or "local")
    where = next((c for c in form["compute"] if c["id"] == compute), None)
    if where is None or not where["startable"]:
        return 400, {"error": (where or {}).get("why") or "Choose where it runs."}
    works = str(body.get("works_on") or "")
    option = next((o for o in shown["works_on"] if o["id"] == works), None)
    if works == "nothing" and (quiet or scheduled) \
            or quiet and works == "files" and files is not None:
        option = {"available": True}
    if option is None or not option["available"]:
        return 400, {"error": (option or {}).get("why") or "Choose what it works on."}
    docs = body.get("documents") or []
    if not isinstance(docs, list) or not all(isinstance(d, str) for d in docs):
        return _both(400, saying("The documents could not be read."))
    if docs and works != "documents":
        return _both(400, saying("Documents are only given when it works on documents you "
                                 "attach."))
    if works == "documents" and not docs:
        return _both(400, saying("Attach at least one document."))
    if len(docs) > MAX_DOCUMENTS:
        return _both(400, saying("Attach at most {n} documents.", n=MAX_DOCUMENTS))
    usd, why = _usd(body.get("max_usd"))
    if usd is None:
        return _both(400, why)
    run_id = new_run_id()
    ui = _ui_dir(state, run_id)
    repo = ""
    record = {"run_id": run_id, "entry": m.id, "entry_point": p.id, "works_on": works,
              "model": model, "second_model": second, "compute": compute, "max_usd": usd,
              "request_id": request_id,
              # Who started it: the person (""), Haskap for a service (harness.entries.services)
              # or a setup step its page shows as an install (harness.entries.setup).
              "purpose": purpose}
    if form["confirm"]:
        # What the person confirmed for this run, in the words they were shown.
        record["confirmed"] = form["confirm"]
    # Project memory: notes for a run on the project, unless "don't use memory for this run"
    # (then nothing is kept from it either: harness.memory.sync passes it over).
    notes = ""
    if works == "project" and body.get("memory") is not False and form["memory"]["available"]:
        from harness import memory

        try:
            notes = memory.notes_for(form["project"]["path"], task)
        except Exception:  # noqa: BLE001 - memory that cannot be read gives no notes
            notes = ""
    record["memory"] = body.get("memory") is not False and works == "project"
    # Web search and pages through Haskap, unless turned off for this run.
    record["search"] = body.get("search") is not False
    record["memory_notes"] = bool(notes)
    from harness.custom_entries import tools

    try:
        # (Makes this window's folder for the run.)
        _write(ui / "started.json", {**record, "at": time.time(), "prepared": False})
        if works == "documents":
            copy_documents(state, docs, ui / "documents")
            repo = str(ui / "documents")
        elif works == "project":
            repo = form["project"]["path"]
        elif works == "files":
            repo = str(ui / "documents")
            tools.take(files, Path(repo))
        if agents and isinstance(body.get("kept"), Path):
            tools.take(body["kept"], ui / "files")
        from harness.host import asked
        from harness.host import workflow as hw

        wf = workflow_of(m, p, task, shared=bool(repo), model="", notes=notes,
                         background=quiet or (record["purpose"] in BACKGROUND
                                              and not (scheduled and works == "project")),
                         given=body.get("given") if agents else None)
        if not agents and not quiet:
            # (The person wrote the task here, the address of their app with it.)
            from harness.entries import target

            target.fill(wf)
        hw.parse(wf)
        _write(ui / "workflow.json", wf)
    except ValueError as exc:
        return 422, {"error": str(exc)}
    except OSError as exc:
        return _both(500, saying("The run could not be prepared: {error}.",
                                 error=type(exc).__name__))
    goal = (task.splitlines()[0][:200] if task else m.outcome)
    # The project's own test command, for Haskap's checks of a change to it.
    tests = project_test_command(state, repo) if works == "project" else ""
    if tests:
        record["test_command"] = tests
    if works == "project" and _code(p):
        # (Those the start names; for a scheduled job, those of the run it goes on from and, as the person may have
        # named more since, their last ones there; else their last ones.)
        from harness.runtime import ui_target

        named, of = body.get("protected"), _read(_ui_dir(state, str(body.get("from_run") or "-")) / "started.json")
        record.update(may_not_change(repo, ("start", named), *(
            [("run", of["protected"]), ("project", [x for x in ui_target.protected(repo) if x not in of["protected"]])]
            if not isinstance(named, list) and isinstance(of, dict) and of.get("protected") else [])))
    from harness.entries import project_names

    # (A job one project's run set is done with what the entry keeps for that project.)
    kept_for = body.get("kept_for") if scheduled and isinstance(body.get("kept_for"), project_names.KeptFor) else ""
    return launch(state, run_id, record, model=model or NO_MODEL, usd=usd, goal=goal, repo=repo,
                  second=second, machine=compute if where["kind"] == "machine" else "",
                  search=record["search"], test_command=tests,
                  # (Another's task is no word of the person's: an agent's, a scheduled job's.)
                  asked=asked.of(wf) if not purpose else None,
                  extra=(f"--kept-for={kept_for}",) if kept_for and not repo else ())


# What the files a run may not change come from, as its record says and its page shows: written on its plan's card,
# set for the schedule, for the workflow before a merge, by a start itself, the list of the run it goes on from, of
# the run that made the pull request it changes, or the one the person gave last for the project.
PROTECTED_FROM = ("plan", "schedule", "workflow", "start", "run", "pull_request", "project")


# Returns: What the record of a run on the project at ``path`` keeps of the files it may not change, for launch to give
#   it: {"protected": [entry], "protected_from": [{"from" (PROTECTED_FROM), "entries"}]}, {} for none. ``lists``: what
#   is set for it, each (from, entries, or None where nothing was set); all that were set hold together, and with
#   none of them the person's last list for the project does.
def may_not_change(path: str, *lists: tuple[str, list[str] | None]) -> dict:
    from harness.runtime import ui_target

    given = [(k, x) for k, x in lists if isinstance(x, list)] or [("project", ui_target.protected(path))]
    rows = [{"from": k, "entries": x} for k, x in ((k, [e for e in x if isinstance(e, str) and e]) for k, x in given) if x]
    return {"protected": list(dict.fromkeys(e for r in rows for e in r["entries"])), "protected_from": rows} \
        if rows else {}


# Returns: The run id a start request request_id already started, or "".
def repeated(request_id: str) -> str:
    with _LOCK:
        return _REQUESTS.get(request_id, "") if request_id else ""


# Returns: A new host run id.
def new_run_id() -> str:
    return time.strftime("host-%Y%m%d-%H%M%S-") + secrets.token_hex(3)


# Starts `harness host run` for run_id on the workflow already written in this window's folder
# for it (workflow.json), as a start from an entry's page or from a plan (harness.ui.plan_runs)
# does: on model (the run's "route/model"), with the spending limit usd, the goal, the
# repository repo ("" for none), a second connection and a machine when given, and web
# search through Haskap unless search is False; record is what started.json keeps (with its
# "request_id": the same request again starts nothing new). test_command is the test command
# Haskap's checks run on a code change (project_test_command of the project; "" for none), and
# record's "protected" the files, folders and patterns the run may not change;
# asked are the steps' tasks that are the person's own words (harness.host.asked; None: no step's is known to be);
# extra are more of `harness host run`'s options (a follow-up round's --start-ref, --follow-up).
# Returns: (202, {"run_id"}) or (500, {"error"}).
# Returns: The models a run's modifiers give its steps ("route/model" refs; Mix).
def step_models(modifiers) -> list[str]:
    out = []
    for x in modifiers or []:
        if isinstance(x, dict) and x.get("kind") == "model":
            try:
                ref = json.loads(x.get("settings") or "{}").get("model")
            except (ValueError, TypeError, AttributeError):
                ref = None
            if ref:
                out.append(str(ref))
    return out


# Returns: Whether a run whose model calls go to ``models`` ("route/model" refs: its model, its
#   second model, each step's) can spend money: one of them on an API key or OpenRouter, which
#   bill per call, or ``bills`` (a step that searches the web on a key, search_bills). A run on
#   plans and local models alone spends none, so no dollar limit or spending is said of it:
#   its limits are its plans' own usage.
def may_spend(models, bills: bool = False) -> bool:
    from harness.entries import support

    if bills:
        return True
    for ref in models:
        route = str(ref or "").split("/", 1)[0]
        if route and str(ref) != NO_MODEL \
                and support.connection_of(route) in ("api_key", "openrouter"):
            return True
    return False


def launch(state, run_id: str, record: dict, *, model: str, usd: float, goal: str, repo: str,
           second: str = "", machine: str = "", search: bool = True,
           modifiers: list | None = None, test_command: str = "",
           asked: dict[str, str] | None = None, extra: tuple[str, ...] = ()) -> tuple[int, dict]:
    ui = _ui_dir(state, run_id)
    _write(ui / ASKED, asked or {})
    argv = _host_argv(state, "run", str(ui / "workflow.json"), "--model", model,
                      # The goal is the person's words: bound to its flag (--goal=...), so text
                      # that looks like a flag ("--no-search") is the goal, never an option.
                      "--max-usd", f"{usd:g}", f"--goal={goal}", "--run-id", run_id,
                      "--asked", str(ui / ASKED),
                      *(["--repo", repo] if repo else []),
                      # Bound to its flag, as the goal is: the command is never an option.
                      *([f"--test-command={test_command}"] if repo and test_command else []),
                      # (The files it may not change, as its record has them: a run started again keeps them.)
                      *([f"--protected={p}" for p in record.get("protected") or []] if repo else []),
                      *(["--second-model", second] if second else []),
                      *(["--machine", machine] if machine else []),
                      *([] if search else ["--no-search"]),
                      # How this run goes, attached by Haskap (never in the workflow).
                      *(["--modifiers", json.dumps(modifiers)] if modifiers else []),
                      # A follow-up round's start and the pull request it fixes
                      # (harness.ui.run_finish).
                      *extra)
    # The same request twice at once (a double click, a duplicate POST) starts one run: the
    # request id is claimed for this run before anything starts.
    request_id = str(record.get("request_id") or "")
    with _LOCK:
        if request_id and _REQUESTS.get(request_id, run_id) != run_id:
            return 202, {"run_id": _REQUESTS[request_id], "repeated": True}
        if request_id:
            if len(_REQUESTS) > 512:
                _REQUESTS.clear()
            _REQUESTS[request_id] = run_id
    if "spends" not in record:
        # (Whether it can spend money at all: on plans and local models alone it cannot.)
        record = {**record, "spends": may_spend([model, second, *step_models(modifiers)])}
    _write(ui / "started.json", {**record, "at": time.time(), "prepared": True})
    from harness.ui import run_help

    # The estimate shown before Start, kept for estimated against actual on its page.
    run_help.remember(state, ui, model, second)
    try:
        proc = _spawn(state, run_id, argv, "start")
    except AlreadyRunning:
        return 202, {"run_id": run_id, "repeated": True}
    except OSError as exc:
        if request_id:
            with _LOCK:
                if _REQUESTS.get(request_id) == run_id:
                    del _REQUESTS[request_id]
        return _both(500, saying("The run could not be started: {error}", error=str(exc)))
    _write(ui / "started.json", {**_read(ui / "started.json"), "pid": proc.pid})
    return 202, {"run_id": run_id}


# ------------------------------------------------------------------ a run's page

# What the events of a run are said with (harness/platform/shared/native/src/ui/run_events.rs says which
#   sentence a record is and with which values).
EVENT_WORDS = {
    # How a run ended, and a run set up, started and gone back.
    "end_completed": N_("Finished"),
    "end_target_unmet": N_("Ended without what you asked for"),
    "end_external_blocker": N_("Could not go on"),
    "end_resources_exhausted": N_("Ran out of steps"),
    "ended_as": N_("{ending}: {detail}"),
    "set_up": N_("The run was set up."),
    "started": N_("Started."),
    "resumed": N_("Resumed."),
    "went_back": N_("Went back to {step} of an earlier run, with what was done before it: that is what the lines "
                    "above say."),
    # The word for a status, outcome or decision code of a record (English shows each code itself).
    "code_completed": N_("completed{#a run or step ended}"),
    "code_failed": N_("failed{#a run or step ended}"),
    "code_stopped": N_("stopped{#a run or step ended}"),
    "code_passed": N_("passed{#a check}"),
    "code_blocked": N_("blocked{#a step}"),
    "code_approve": N_("approve{#a person's decision}"),
    "code_revise": N_("revise{#a person's decision}"),
    "code_reject": N_("reject{#a person's decision}"),
    "code_review": N_("review{#a person's decision}"),
    "code_approved": N_("approved{#an approval mode's decision}"),
    "code_asked": N_("asked{#an approval mode's decision}"),
    # The steps of the one-step workflow (another workflow's by their own id), and how a step ended.
    "step_run": N_("the entry"),
    "step_check": N_("Haskap's checks"),
    "step_approve": N_("your decision"),
    "checks_passed": N_("Haskap's checks passed."),
    "checks_passed_why": N_("Haskap's checks passed: {detail}."),
    "checks_failed": N_("Haskap's checks did not pass."),
    "checks_failed_why": N_("Haskap's checks did not pass: {detail}."),
    "decision": N_("Decision: {outcome}."),
    "decision_why": N_("Decision: {outcome} ({detail})."),
    "step_ended": N_("Step {step} ended {outcome}."),
    "step_ended_why": N_("Step {step} ended {outcome}: {detail}."),
    "answer_read": N_("{model} read this step's answer for Haskap, because its records left it unclear "
                      "whether the step was done."),
    # An entry: its start, its end, its questions, and a grant withdrawn from it (what for, and why).
    "entry_started": N_("{entry} started in its sandbox."),
    "entry_started_model": N_("{entry} started in its sandbox, on {model}."),
    "entry_started_models": N_("{entry} started in its sandbox, on {models}."),
    "and": N_("{one} and {other}"),
    "deliverable": N_("{n} deliverable"),
    "deliverables": N_("{n} deliverables"),
    "problem": N_("{n} problem"),
    "problems": N_("{n} problems"),
    "made_problems": N_("{deliverables}; {problems}"),
    "entry_ended": N_("{entry} ended {status}: {detail} ({counts})."),
    "asked_you": N_("{entry} asked you: “{question}” It waits for your answer."),
    "you_answered": N_("You answered “{question}”: “{answer}”."),
    "unanswered": N_("No answer came to “{question}”."),
    "unanswered_why": N_("No answer came to “{question}”: {why}."),
    "withdrawn": N_("Its question “{question}” was withdrawn."),
    "withdrawn_why": N_("Its question “{question}” was withdrawn: {why}."),
    "withdrew_one": N_("Haskap withdrew {use} for {entry} ({grant}) after {n} request, because {ended}."),
    "withdrew": N_("Haskap withdrew {use} for {entry} ({grant}) after {n} requests, because {ended}."),
    "grant_model": N_("its model access"),
    "grant_second_connection": N_("its second connection's model access"),
    "grant_safety_check": N_("a safety check's model access"),
    "grant_review": N_("a review's model access"),
    "grant_answer_check": N_("the model access for reading an answer"),
    "grant_search": N_("its web search access"),
    "grant_other": N_("its access"),
    "ended": N_("it ended"),
    "ended_answered": N_("it was answered"),
    "ended_finished": N_("it finished"),
    "ended_stopped": N_("it was stopped"),
    "ended_failed": N_("it failed"),
    "ended_expired": N_("the access had expired"),
    # Why it waits.
    "decide": N_("approve, revise or reject"),
    "waits_decision": N_("Waiting for your decision: {question}"),
    "paused_budget": N_("Paused at its spending limit before {step}: {question}"),
    "paused_machine": N_("Paused before {step}, which its machine cannot take: {question}"),
    "paused_plan": N_("Paused before {step}, for Haskap's change to the plan."),
    "paused_you": N_("Paused by you before {step}."),
    # Its change approved, applied and published.
    "approval_mode": N_("Your approval mode {decision}: {reason}"),
    "applied": N_("The change was put on branch {branch} of {repo}."),
    "pushed": N_("You pushed branch {branch} to {repo}."),
    "opened_pr": N_("You opened pull request #{number} on {repo}."),
    "marked_ready": N_("You marked pull request #{number} ready for review."),
    "merged_pr": N_("You merged pull request #{number} ({method})."),
    # A route that runs beside others, and a member of a team.
    "member_started": N_("{agent} started {member}: {task}."),
    "member_stopped": N_("{member} was stopped: {detail}."),
    "member_conflict": N_("{member} was brought in. It and {agent} changed the same places in {files}, "
                          "which {agent} settles."),
    "route_started": N_("{route} started, beside the other routes."),
    "route_started_on": N_("{route} started on {machine}, beside the other routes."),
    "route_waits": N_("{route} waits for room on {machine}: other steps are using it."),
    "route_share": N_("{route} has used its share of the spending limit. It goes on with what another "
                      "route leaves."),
    "route_tests_passed": N_("The project's tests pass with the routes' work together."),
    "route_tests_failed": N_("The project's tests fail since {route} was brought in: {detail}. An agent puts it "
                             "right."),
    "route_tests_mended": N_("The project's tests pass again."),
    "route_tests_left": N_("The project's tests still fail since {route} was brought in: {detail}."),
    "route_completed": N_("{route} finished."),
    "route_failed": N_("{route} did not finish."),
    "route_failed_why": N_("{route} did not finish: {detail}."),
    "route_merged_one": N_("{route} was brought in: {n} file changed."),
    "route_merged": N_("{route} was brought in: {n} files changed."),
    "route_conflict": N_("{route} changed the same places as another route in {files}."),
    "and_more": N_("{files} and {n} more"),
    # One of the two attempts at a step.
    "attempt_started": N_("{name} started its attempt, on a copy of its own."),
    "attempt_waits": N_("{name} waits for room on {machine}: other steps are using it."),
    "attempt_share": N_("{name} has used its share of the spending limit. It goes on with what the other leaves."),
    "attempt_completed": N_("{name} finished its attempt."),
    "attempt_failed": N_("{name} did not finish."),
    "attempt_failed_why": N_("{name} did not finish: {detail}."),
    "attempt_merged_one": N_("{name}'s work was brought in: {n} file changed."),
    "attempt_merged": N_("{name}'s work was brought in: {n} files changed."),
    # Haskap's control of a running entry.
    "browser_stopped": N_("Its browser was stopped before {action} on {url}; it waits for your approval."),
    "you_approved": N_("You approved {action} on {url}."),
    "you_declined": N_("You declined {action} on {url}."),
    "an_action": N_("an action"),
    "the_action": N_("the action"),
    "action_login": N_("a login"),
    "action_payment": N_("a payment"),
    "action_purchase": N_("a purchase"),
    "held": N_("Paused inside the entry."),
    "held_why": N_("Held inside the entry: {reason}."),
    "let_go": N_("Resumed inside the entry."),
    "plan_place": N_("{entry} waits for its turn on {plan}: as many steps as you allow at once are "
                     "working on it (Settings, Models)."),
    "plan_place_taken": N_("{entry} has its turn on {plan}."),
    "control_stop": N_("Haskap stopped the entry"),
    "control_gate_refused": N_("Haskap refused a connection it tried to make"),
    "control_browser_limit": N_("Its browser reached the run's page-visit limit"),
    "control_hosts_reached": N_("It connected to the hosts of its own"),
    "control_hosts_allowed": N_("Its way out allows the hosts its run was given"),
    "control_web_reached": N_("It read public web pages from these sites"),
    "control_web_limit": N_("It reached the run's web limit"),
    "control": N_("Control: {control}"),
    "did": N_("{what}."),
    "did_why": N_("{what}: {why}."),
    # Haskap's general checks of a result: what each is called, how it ended and what it found.
    "check_review": N_("Review by another model family"),
    "check_quotes": N_("Quotations"),
    "check_findings": N_("Check step"),
    "check_measure": N_("Measured again"),
    "check_is_passed": N_("Passed"),
    "check_is_failed": N_("Did not pass"),
    "check_is_blocked": N_("Did not pass"),
    "check_is_not_reviewed": N_("Not reviewed"),
    "quote": N_("\"{quote}\" (cited: {source}): {why}"),
    "no_rule": N_("(no rule)"),
    "finding_at": N_("{finding} at {where}"),
    "finding_says": N_("{finding}: {message}"),
}

_NATIVE = native.part("run_steps")
_WEB = native.part("run_web")
_EVENTS = _NATIVE.Events(native.part("words").Sentences(EVENT_WORDS, _WORDS))
_STEPS = _NATIVE.Steps(_EVENTS, MAX_EVENTS, MAX_ARTIFACT)

# end_words(kind) -> str. Returns: What each kind of ending is called ("" for one not named here).
end_words = _EVENTS.end_words

# grant_words(r) -> str. Returns: A revoked grant (an adapter_grant_revoked record) in the person's words: what
#   it was for, its grant id, how many requests it carried and why it ended.
grant_words = _EVENTS.grant_words

# result_check_view(r) -> dict. Returns: One of Haskap's general checks of a result (a host_result_check record)
#   for the run page: {"node", "check", "label", "status", "status_words", "detail", "model", "items" (the
#   first 5 of what it found, in words: each finding, quotation not found with its claimed source, scanner
#   finding or measurement), "more" (how many more)}.
result_check_view = _EVENTS.result_check_view

# event_words(r, calls_model=True) -> str. Returns: An audit event of a host run in the person's words, or "" for
#   one not shown. calls_model is False for a run of an entry that calls no model (its model is not named).
event_words = _EVENTS.event_words


# Returns: The run's general checks of its results (host_result_check records), the latest
#   of each check at each check step, in the order they first ran (result_check_view each).
def result_checks_of(folder: Path) -> list[dict]:
    return _STEPS.result_checks_of(folder)


# Returns: The run's live previews now (harness.ui.previews.of_run).
def _previews(folder: Path) -> list[dict]:
    from harness.ui import previews

    return previews.of_run(folder)


# Returns: The ports the run's entries expose to this computer now (previews.exposed_of).
def _exposed(folder: Path) -> list[dict]:
    from harness.ui import previews

    return previews.exposed_of(folder)


# Returns: The run's images (harness.runtime.images.run_images): how many, what they cost and
#   which connection paid; None for a run that made none.
def _run_images(folder: Path) -> dict | None:
    from harness.runtime import images

    return images.run_images(folder)


# Returns: The web searches the run's entries made, and the pages Haskap opened for them,
#   oldest first, as the page shows them: [{"at", "kind" (search | fetch), "query" (a
#   search's) or "url" and "title" (a page's), "status" (searched | fetched | refused |
#   failed | none), "why", "backend",
#   "results" ([{"title", "url"}]), "searches" (for a provider's own search: how many it
#   ran)}], at most MAX_EVENTS (harness.entries.search_service.searches).
def searches_of(folder: Path) -> list[dict]:
    from harness.entries import search_service

    return _WEB.search_rows(search_service.searches(folder)[-MAX_EVENTS:], search_service.shown_usd)


# Returns: What the run's web searches were billed to a key (search_service.paid_total), or None.
def paid_search_of(folder: Path) -> dict | None:
    from harness.entries import search_service

    return search_service.paid_total(search_service.searches(folder))


# Returns: The pages the run's entries' browsers visited and what else their relay recorded,
#   oldest first, as the page shows them (harness.runtime.browser_relay's browser.jsonl):
#   [{"at", "kind" (page | frame | download | approval | command), "status", "url", "why",
#   "http_status", "n", "limit", "action", "name"}], each page's answer folded into its row,
#   at most MAX_EVENTS (the latest).
def browser_of(folder: Path) -> list[dict]:
    from harness.runtime import browser_relay

    return _WEB.browser_rows(browser_relay.rows(Path(folder) / browser_relay.RECORD), MAX_EVENTS)


# Returns: What the run's browser waits for your approval of, or None: {"id", "action", "url",
#   "what", "question", "asked_at"} (harness.entries.browser_approval).
def browser_approval_of(folder: Path) -> dict | None:
    from harness.entries import browser_approval

    got = browser_approval.pending(folder)
    if got is None:
        return None
    return {"id": str(got.get("id") or ""), "action": str(got.get("action") or ""),
            "url": str(got.get("url") or ""), "what": str(got.get("what") or ""),
            "question": browser_approval.question(got), "asked_at": str(got.get("asked_at") or "")}


# Returns: The questions the run's entry asked you and waits for the answers to, oldest
#   first: [{"id", "question", "choices": [{"label", "detail"}], "other", "entry_id",
#   "asked_at", "max_s", "step" (its node), "step_n" (its place among the run's steps, from 1;
#   0 when not known), "step_name", "asker" (who asks: the step's entry or agent, by name)}]
#   (harness.entries.ask_person).
def asking_of(folder: Path) -> list[dict]:
    from harness.entries import ask_person
    from harness.host import workflow as hw

    wf = _read(folder / "host" / "workflow.json")
    tries = hw.attempts(wf if isinstance(wf, dict) else {})
    steps = [n for n in ((wf or {}).get("nodes") or []) if isinstance(n, dict)
             and n.get("type") in ("entry", "agent", "extracted")] if isinstance(wf, dict) else []
    out = []
    for q in ask_person.pending(folder):
        # (Answered already, its entry not yet given the answer: it waits on no one.)
        if ask_person.take(folder, str(q.get("id") or "")) is not None:
            continue
        entry = str(q.get("entry_id") or "")
        # (One of two attempts at a step asks for its step.)
        node = hw.step_of(tries, str(q.get("step") or ""))
        n = next((k for k, s in enumerate(steps, 1) if s.get("id") == node), 0) or next(
            (k for k, s in enumerate(steps, 1) if entry and s.get("entry") == entry), 0)
        s = steps[n - 1] if n else {}
        name = ((_entry_view(entry)["entry"] or {}).get("name") if entry else "") or \
            str(s.get("label") or s.get("agent") or "") or tr("The run")
        # (What Haskap itself asks for a route, harness.host.routes.ANSWERS, is its own words.)
        say = str if entry else tr_known
        own = q.get("say") if not entry and isinstance(q.get("say"), dict) else None
        if own:
            # (A question Haskap kept as sayings: said in the person's language.)
            lines = [saying_text(x) for x in own.get("question") or ()]
            named = [[saying_text(x) if x else "" for x in c] for c in own.get("choices") or ()]
            q = {**q, "question": "\n".join(lines) or q.get("question"),
                 "choices": [{"label": a, "detail": b} for a, b in named] or q.get("choices")}
            say, name = str, "Haskap"
        out.append({"id": str(q.get("id") or ""), "question": str(q.get("question") or ""),
                    "choices": [{"label": say(str(c.get("label") or "")),
                                 "detail": say(c["detail"]) if c.get("detail") else ""}
                                for c in q.get("choices") or () if isinstance(c, dict)],
                    "other": bool(q.get("other", True)), "entry_id": entry,
                    "asked_at": str(q.get("asked_at") or ""), "max_s": int(q.get("max_s") or 0),
                    "step": str(s.get("id") or node), "step_n": n,
                    "step_name": str(s.get("label") or s.get("entry") or ""), "asker": name})
    return out


# Returns: The run's events in words, oldest first: [{"at", "event", "text", "node" (the
#   step it is about, "" for the run's own)}], at most MAX_EVENTS (the latest).
def events_of(folder: Path, calls_model: bool = True) -> list[dict]:
    return _STEPS.events_of(folder, calls_model)


# Returns: A decision's question in the person's language when it is one of Haskap's own (the
#   question of a run started from an entry's page, or of a planned task: Is this what you asked
#   for?, with its Stop if: and the task's own words), else as it is (a workflow's own words).
def question_words(q: str) -> str:
    if q == "Approve the change?":
        return tr("Approve the change?")
    m = re.fullmatch(r"Keep what (.+) made\?", q)
    if m:
        return tr("Keep what {name} made?", name=m.group(1))
    m = re.fullmatch(r"(.+) and another route changed the same places in (.+?)(?: and (\d+) more)?"
                     r"\. Go on with these files as they are now\?", q, re.DOTALL)
    if m:
        name, files, more = m.groups()
        if more:
            files = tr("{files} and {n} more", files=files, n=more)
        return tr("{name} and another route changed the same places in {files}. Go on with these "
                  "files as they are now?", name=name, files=files)
    m = re.fullmatch(r"Is this what you asked for\?(?: Stop if: (.+)\.)?", q, re.DOTALL)
    if m:
        return tr("Is this what you asked for? Stop if: {kill}.", kill=m.group(1)) if m.group(1) \
            else tr("Is this what you asked for?")
    return q


# Returns: Whether asking for changes at person step ``node`` of workflow ``wf`` takes the run
#   back to its steps: an edge from it taken on "revise", with rounds left by its max (the
#   revise answers that step has had, folder's audit). A workflow with none (one imported or
#   edited without it) would end the run instead, so Ask for changes is not offered there. Where
#   routes' work is brought together, an agent settles the files again as the person says.
def revisable(wf, folder: Path, node: str) -> bool:
    if any(n.get("id") == node and n.get("type") == "routes"
           for n in (wf or {}).get("nodes") or [] if isinstance(n, dict)):
        return True
    edges = [e for e in (wf or {}).get("edges") or [] if isinstance(e, dict)
             and e.get("from") == node and "revise" in (e.get("when") or [])]
    if not node or not edges:
        return False
    most = edges[0].get("max")
    if not isinstance(most, int) or isinstance(most, bool):
        return True
    used = sum(1 for r in _STEPS.rows(folder) if r.get("event") == "host_step" and r.get("node") == node
               and r.get("outcome") == "revise")
    return used < most


# Returns: When the person asked for changes on the run (each a new round of its steps, in the
#   same conversation): [{"at", "note"}], oldest first, from its host_step records of a person
#   step answered revise.
def rounds_of(folder: Path) -> list[dict]:
    return _STEPS.rounds_of(folder)


# Returns: Why `harness host` refused the last action this window started for run_id (it exited
#   2, refused before anything ran: what it printed last), or "".
def _refused(state, run_id: str) -> str:
    with _LOCK:
        got = _PROCS.get(run_id)
    if got is None or got[0].poll() != 2:
        return ""
    lines = [x for x in _output_tail(state, run_id, 1200).splitlines() if x.strip()]
    return lines[-1][:600] if lines else tr("Haskap could not do that.")


# Returns: The last chars characters of what the run's process printed ("" when none).
def _output_tail(state, run_id: str, chars: int = 3000) -> str:
    try:
        with open(_ui_dir(state, run_id) / "output.log", "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - chars))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# Returns: The entry node of a host workflow's data (the first), or {}.
def _entry_node(wf) -> dict:
    nodes = (wf or {}).get("nodes") if isinstance(wf, dict) else None
    return next((n for n in nodes or [] if isinstance(n, dict) and n.get("type") == "entry"), {})


# Returns: (status, GET /api/entry-runs/<id>): {"run_id", "state" (running | waiting | paused
#   | ended | interrupted | stopped | starting | not_started), "status", "entry" ({"id",
#   "name", "credit"} or null), "task", "model", "max_usd", "spent_usd", "started", "applied",
#   "question", "reason", "approval_mode", "events", "changes", "output" (what its process
#   printed, when it did not start or was interrupted), "can": {"decide", "revise" (Ask for
#   changes takes it back to its steps: revisable), "pause", "resume", "stop"}, "connect" (what
#   it needs
#   connected that is not: harness.ui.run_connect.needed), "busy" (a process this window
#   started for it still runs), "refused" (why the last action started here was refused, or
#   ""), "steps" (its catalog steps: _steps_of),
#   "plan" (the plan it was started from: _plan_of, or null), "where" (the machine its
#   entry steps run on, {"id", "name"}, or null for this computer), "away" (while it runs,
#   the id of the first machine other than this computer that a step of it is given, or ""),
#   "compute" (where a resume may run its steps still to run:
#   harness.ui.plan_runs.compute_of_plan, when it can resume),
#   "publish" (where publishing its approved change to GitHub stands: harness.host.publish.view,
#   or null before a change was approved), "protected" (_protected_said), "asking" (the questions its entry asked you and
#   waits for the answers to, while it runs: asking_of), "rounds" (each time you asked for
#   changes: rounds_of), "flow" (the steps you count: flow_of), "progress" ({"n", "of"}:
#   progress_of), "stages" (every step with its state and times: stages_of), "time_left" (while it
#   runs: _time_left) and harness.ui.run_finish.view_parts' "decision", "finish", "budget",
#   "plan_limit", "failure", "replaced", "retries", "left" and "scheduled", "plan_asked", and "back"
#   (harness.ui.go_back.view_part).
def view(state, run_id: str) -> tuple[int, dict]:

    if not RUN_ID.match(run_id or ""):
        return 404, {"error": tr("There is no such run.")}
    folder = root_of(state) / run_id
    started = _read(_ui_dir(state, run_id) / "started.json")
    desc = _describe(folder) if folder.is_dir() and not folder.is_symlink() else None
    busy = _busy(run_id)
    if desc is None:
        if not isinstance(started, dict) or started.get("prepared") is False:
            return 404, {"error": tr("There is no such run.")}
        state_now = "starting" if busy else "not_started"
        out = {"run_id": run_id, "state": state_now, "status": {}, "events": [],
               "output": "" if busy else _output_tail(state, run_id), "busy": busy,
               "can": {"decide": False, "revise": False, "pause": False, "resume": False,
                       "stop": False}}
        out.update(_entry_view(started.get("entry")), task="", model=started.get("model", ""),
                   max_usd=started.get("max_usd"), spent_usd=None, started="", applied=None,
                   question="", reason="", approval_mode={}, changes=None,
                   steps=_steps_of(_read(_ui_dir(state, run_id) / "workflow.json")),
                   stages=stages_of(folder, _read(_ui_dir(state, run_id) / "workflow.json"),
                                    state_now),
                   plan=_plan_of(started))
        out["connect"] = _connect(None, started.get("entry"), [out["output"]])
        out["protected"] = _protected_said(started)
        _money_said(out, started)
        return 200, out
    status = desc.get("status") or {}
    wf = _read(folder / "host" / "workflow.json")
    node = _entry_node(wf)
    st = desc["state"]
    if st != "running" and _stopped_by_you(state, run_id, folder):
        st = "stopped"
    reason = str(status.get("reason") or "")
    changes = _read(folder / "host" / "changes.json")
    calls = bool(started.get("model")) if isinstance(started, dict) else True
    deciding = st == "waiting" and reason == "person" and not busy
    can = {"decide": deciding,
           # Ask for changes: only where the workflow takes it back to its steps, rounds left.
           "revise": deciding and revisable(wf, folder, str(status.get("node") or "")),
           "pause": st == "running" and not (folder / "pause.json").exists(),
           # A running run holding its entry for a pause resumes in the same process.
           "resume": (st in ("paused", "interrupted", "stopped") and not busy)
           or (st == "running" and (folder / "pause.json").exists()),
           "stop": st == "running"}
    # What its records say, all from one look at them: its events, rounds, checks, steps and how far it is.
    told = _STEPS.page(folder, wf, st, str(status.get("outcome") or ""), calls)
    out = {"run_id": run_id, "state": st, "status": status, "busy": busy,
           "task": str(node.get("task") or ""), "model": desc.get("model", ""),
           "calls_model": calls,
           "max_usd": desc.get("max_usd"), "spent_usd": desc.get("spent_usd"),
           "started": desc.get("started", ""), "applied": desc.get("applied"),
           "question": question_words(str(status.get("question") or "")), "reason": reason,
           "detail": str(status.get("detail") or ""), "outcome": str(status.get("outcome") or ""),
           "outcome_words": end_words(str(status.get("outcome") or "")),
           "approval_mode": status.get("approval_mode") or {},
           "not_reviewed": str(status.get("not_reviewed") or ""),
           "pause_asked": (folder / "pause.json").exists(),
           "events": told["events"], "searches": searches_of(folder),
           # What its web searches were billed to a key, when any was (search_service.paid_total).
           "paid_search": paid_search_of(folder),
           # Each time the person asked for changes: the run's next round of its steps.
           "rounds": told["rounds"],
           # The images its entries made: how many, what they cost and which connection paid.
           "images": _run_images(folder),
           # Its entries' live previews: the servers listening in their jails now.
           "previews": _previews(folder) if st == "running" else [],
           # The ports its entries expose to this computer now, for the person's own programs
           # (ZAP's proxy for their browser: harness.ui.previews.exposed_of).
           "exposed": _exposed(folder) if st == "running" else [],
           "browser": browser_of(folder),
           "browser_approval": browser_approval_of(folder) if st == "running" else None,
           # The questions its entry asked you and waits for the answers to (ask_person).
           "asking": asking_of(folder) if st == "running" else [],
           "checks": told["checks"],
           "changes": changes if isinstance(changes, dict) else None,
           "output": _output_tail(state, run_id) if st in ("interrupted", "stopped") else "",
           "refused": _refused(state, run_id), "can": can}
    out.update(_entry_view(node.get("entry") or (started or {}).get("entry")))
    out.update(steps=told["steps"], plan=_plan_of(started), flow=told["flow"], progress=told["progress"],
               stages=told["stages"])
    # (The steps you count name the model each is on now, as its row in the list of steps does.)
    now = {s["id"]: s["model_now"] for s in out["stages"]}
    for s in out["flow"]:
        s["model_now"] = now.get(s["id"], "")
    out["time_left"] = _time_left(state, run_id, wf, out) if st == "running" else None
    settings = _read(folder / "host" / "run.json")
    machine = str((settings or {}).get("machine") or "") if isinstance(settings, dict) else ""
    out["where"] = {"id": machine, "name": _machine_name(machine)} if machine else None
    # (A step with no machine of its own runs on the run's; "this-pc" is this computer's own Incus.)
    on = [str(n.get("machine") or machine or "local") for n in (wf or {}).get("nodes") or []
          if n.get("type") in ("entry", "agent", "extracted")]
    out["away"] = next((m for m in on if st == "running" and m not in ("local", "this-pc")), "")
    # How this run goes (its modifiers, harness.host.modifiers), each in words.
    out["modifiers"] = [{k: str(x.get(k) or "") for k in ("kind", "step", "words")}
                        for x in ((settings or {}).get("modifiers") or [])
                        if isinstance(x, dict)] if isinstance(settings, dict) else []
    out["compute"] = resume_compute(out["steps"]) if can["resume"] and st != "running" else []
    from harness.ui import run_help

    # The "needs you" card, its explanations, and the estimate against what it used.
    out.update(run_help.view_parts(state, run_id, folder))
    out["publish"] = _publish_view(state, folder) if out["applied"] else None
    # What it needs connected that is not, offered in place (harness.ui.run_connect).
    ended = st in ("ended", "interrupted", "stopped") and out["outcome"] != "completed"
    out["connect"] = _connect(folder, (out.get("entry") or {}).get("id"),
                              [out["detail"], out["output"]]) if ended or st == "paused" else []
    # How it ends in its conversation (harness.ui.run_finish): the decision it waits for, the
    # finish card and its pull request, a spending limit's estimate, a plan's usage limit, why it
    # failed, a step sent back and fixed.
    from harness.ui import run_finish

    out.update(run_finish.view_parts(state, run_id, folder, out))
    # What Haskap decided while it drove it (harness.host.live_driving), and whether it looks at
    # what a step made now.
    from harness.host import live_driving

    out["driving"] = live_driving.rows(folder)[-60:]
    out["looking"] = out["state"] == "running" and live_driving.looking(folder)
    # Whether it is paused for the person's answer to a change Haskap would make to its plan (its
    # card is Haskap's message in the chat: harness.ui.run_changes.propose_plan).
    from harness.ui import run_changes

    # Its plan's versions: each change made to it while it ran is a new one.
    out["versions"] = run_changes.versions(folder, int((out["plan"] or {}).get("task_version") or 1))
    # Whether Haskap asks about a change to it: the run waits, or while it runs one of its routes.
    out["plan_asked"] = any(
        p.get("status") == "open" and (run_changes.of_a_route(p) if out["state"] == "running" else
                                       out["state"] == "paused" and p.get("kind") in run_changes.DRIVING)
        for p in run_changes.proposals(folder))
    # The steps it can be gone back to, where it went back from and what went back in it.
    from harness.ui import go_back

    out["back"] = go_back.view_part(state, run_id, folder, "running" if busy else st)
    _note_ledger(out.get("plan"), folder)
    out["protected"] = _protected_said(started)
    _money_said(out, started)
    return 200, out


# Returns: The files a run may not change as its page says them, from its record ``started``: [{"from" (PROTECTED_FROM),
#   "entries", "number" (of the pull request)}], [] for none. (A record from before their source was kept says "plan".)
def _protected_said(started) -> list[dict]:
    if not isinstance(started, dict) or not started.get("protected"):
        return []
    number = (started.get("follow_up") or {}).get("number")
    return [{**r, "number": number} for r in started.get("protected_from")
            or [{"from": "plan", "entries": started["protected"]}]]


# A run that cannot spend money (on plans and local models alone: started.json's "spends",
#   may_spend) says no dollar limit and no spending ("$0.00 of $5.00" would suggest a cost it
#   cannot have): its view's max_usd and spent_usd are None, unless it spent some after all.
#   A run started before "spends" was kept says them as before.
def _money_said(out: dict, started) -> None:
    if not isinstance(started, dict) or started.get("spends") is not False:
        return
    if not out.get("spent_usd"):
        out["max_usd"] = out["spent_usd"] = None


# Brings the ledger of the conversation whose plan started this run up to the run's records
#   (harness.haskap_agents.ledger.sync_run: its steps, spend, deliverables, decisions and pull
#   request, read again only when they changed). Never fails the run page.
def _note_ledger(plan, folder: Path) -> None:
    if not isinstance(plan, dict) or not plan.get("conversation"):
        return
    try:
        from harness.haskap_agents import ledger

        ledger.sync_run(str(plan["conversation"]), folder)
    except Exception:  # noqa: BLE001 - the ledger is Haskap's notes, never the page's
        return
    # A step that finished lands in the area of the conversation's agents whose topic it is
    # about: each may join in once (harness.haskap_agents.groupchat.watch_run, in the background).
    try:
        from harness.haskap_agents import groupchat

        groupchat.watch_run(str(plan["conversation"]), folder)
    except Exception:  # noqa: BLE001 - the group chat never fails the run page
        return


# Returns: What run ``folder`` of entry ``entry_id`` needs connected that is not
#   (harness.ui.run_connect.needed); [] when that cannot be read.
def _connect(folder, entry_id, texts) -> list[dict]:
    from harness.ui import run_connect

    try:
        return run_connect.needed(folder, str(entry_id or ""), texts)
    except Exception:  # noqa: BLE001 - what cannot be read offers nothing, never a crash
        return []


# Returns: The GitHub repository publishing reaches: a test's stand-in (UIState.github_git),
#   else GitHub.
def _git_base(state) -> str:
    from harness.github.remote import GITHUB_WEB

    return getattr(state, "github_git", None) or GITHUB_WEB


# Returns: Where publishing run folder's approved change stands, from its records
#   (harness.host.publish.view; no network), or None when it cannot be read.
def _publish_view(state, folder: Path) -> dict | None:
    from harness.host import publish

    try:
        return publish.view(folder, git_base=_git_base(state))
    except Exception as exc:  # noqa: BLE001 - the run page still shows; publishing says why
        return {"github": False, "why": tr("Haskap could not read this run's publishing "
                                           "({error})", error=type(exc).__name__),
                "can": dict.fromkeys(publish.ACTIONS, False)}


# Returns: The name a machine id is shown by (its label on Settings, Machines), else the id.
def _machine_name(machine: str) -> str:
    from harness.host import cli

    found = next((m for m in cli.machines() if m["id"] == machine), None)
    return (found or {}).get("label") or machine


# Returns: Where a resumed run's steps still to run may go: compute_of_plan of its steps'
#   entries (this computer, or a machine every one can run on); [] when they cannot be
#   read.
def resume_compute(steps: list[dict]) -> list[dict]:
    from harness.ui import entries_routes, plan_runs

    good, _bad = entries_routes._entries()
    if any(str(s.get("entry") or "").startswith("custom-") for s in steps):
        from harness.custom_entries import registry as custom_registry

        good = dict(good)
        custom_registry.add_to(good, {}, (s.get("entry") for s in steps))
    ms = [good[s["entry"]].manifest for s in steps if s.get("entry") in good]
    if not ms:
        return []
    return plan_runs.compute_of_plan(ms)


# Returns: The catalog steps of a host workflow's data, in its order: [{"id", "label", "entry",
#   "name", "credit"}] (entry and extracted nodes; a run started from a plan has one per step).
def _steps_of(wf) -> list[dict]:
    return _STEPS.steps_of(wf)


# Returns: The steps of a host workflow's data the person counts ("step 2 of 4"), in the order
#   they are first reached from its start: [{"id", "type" (entry | agent | extracted |
#   person), "label", "entry", "model", "machine", "route" (the name of the route it runs in,
#   beside others, or of its member of a team; "" for none), "lead" (what the agent that leads the
#   team it is on is called, "" for none)}]; Haskap's own checks and the ends are not counted.
def flow_of(wf) -> list[dict]:
    return _STEPS.flow_of(wf)


# Returns: What agent step ``n`` (a workflow's node, as data) is called as a team's leader: the person's
#   agent by its name, else its host agent.
def leader_name(n: dict) -> str:
    return _STEPS.leader(n)


# Returns: The name of the entry that does step ``n`` (a workflow's node, as data), a host agent's
#   included; "" for a step none does.
def _does(n: dict) -> str:
    return _STEPS.does(n)


# Returns: Whether step ``n`` (a node of a host workflow) works on a model: one of your agents does,
#   an entry when its entry point calls one (harness.entries.manifest.calls_model).
def _step_calls(n: dict) -> bool:
    if n.get("type") != "entry":
        return n.get("type") in ("agent", "extracted")
    from harness.entries import registry
    from harness.entries.manifest import calls_model

    try:
        e = registry.ran(str(n.get("entry") or ""))
    except ValueError:
        e = None
    return e is not None and calls_model(e.manifest, str(n.get("entry_point") or "") or None)


# Returns: Every step of run ``folder`` (its workflow's data ``wf``, the run now in ``state``) as
#   its Workflow lists them, Haskap's checks included, in order: [{"id", "type", "label",
#   "entry", "model" (its own, "" for the run's), "model_now" (the one it was last given to, which a
#   move changes: harness.host.refusals.models_now; "" before it starts), "race"? (of a step two agents try
#   at the same time: harness.ui.race_view.of_run's, or {"state": "planned", "attempts": its planned()}
#   before it starts), "calls_model", "route" and "lead" (flow_of's), "in" (the routes and teams it runs
#   in: _parts_in), "state" (planned | running |
#   waiting | paused | stopped | interrupted | completed | warning | failed | skipped |
#   not_reached: page/status.js), "began", "ended" (ISO times, "" when not known), "detail" (why
#   it failed, "" else)}]. Only the round under way counts: the records after the last time the
#   person asked for changes.
def stages_of(folder: Path, wf, state: str, outcome: str = "") -> list[dict]:
    return _STEPS.stages_of(folder, wf, state, outcome)


# Returns: How long is left of running run ``run_id`` of workflow ``wf`` (its view ``out``):
#   harness.host.step_time.left, or None when nothing is known.
def _time_left(state, run_id: str, wf, out: dict) -> dict | None:
    from harness.host import step_time

    try:
        return step_time.left(wf, out["stages"], root_of(state), run_id, str(out.get("model") or ""))
    except Exception:  # noqa: BLE001 - a run whose times cannot be read is shown without them
        return None


# Returns: The plan a run was started from ({"conversation", "task_version", "workflow", "title"
#   (its task's title, "" for a run started before it was kept)}), as its start recorded it
#   (harness.ui.plan_runs), or None for a run started from an entry's page.
def _plan_of(started) -> dict | None:
    p = (started or {}).get("plan") if isinstance(started, dict) else None
    if not isinstance(p, dict) or not p.get("conversation"):
        return None
    return {"conversation": str(p["conversation"]), "task_version": p.get("task_version"),
            "workflow": str(p.get("workflow") or ""), "title": str(p.get("title") or "")}


# Returns: {"entry": {"id", "name", "credit"} or None} for catalog entry entry_id.
def _entry_view(entry_id) -> dict:
    if not entry_id:
        return {"entry": None}
    try:
        from harness.entries import registry

        # (What ran: an entry replaced since is still what it was.)
        e = registry.ran(str(entry_id))
    except ValueError:
        e = None
    if e is None:
        # One the catalog no longer has (harness.entries.leftovers): its name, and that it is gone.
        from harness.entries import leftovers

        return {"entry": {"id": str(entry_id), "name": str(entry_id),
                          "credit": None, "gone": leftovers.gone(str(entry_id))}}
    from harness.entries import areas

    m = e.manifest
    if getattr(e, "custom", False):
        # (Always said to be custom, with who made it: it has no repository.)
        from harness.custom_entries.registry import named
        from harness.haskap_agents.catalog_view import credit

        return {"entry": {"id": m.id, "name": named(e), "credit": credit(e)}}
    return {"entry": {"id": m.id, "name": m.name,
                      "credit": {"repo": m.upstream.repo, "licence": m.upstream.licence,
                                 "licence_line": areas.licence_line(m),
                                 "allows": areas.terms(m.upstream.licence)[0] + ".",
                                 "version": m.upstream.tag or m.upstream.commit[:12]}}}


# Returns: True when the person stopped run ``run_id`` (its folder ``folder``) with Stop after it
#   last recorded a status: it reads as "stopped" (Stopped by you), never as interrupted.
def _stopped_by_you(state, run_id: str, folder: Path) -> bool:
    stopped = _read(_ui_dir(state, run_id) / "stopped.json")
    if not isinstance(stopped, dict):
        return False
    try:
        seen = (Path(folder) / "host" / "status.json").stat().st_mtime
    except OSError:
        seen = 0.0
    return float(stopped.get("at") or 0) > seen


# Returns: Whether this run still holds its conversation out of Trash, however old it is.
#   Check just this run as the run page does, including a start before its folder exists.
def unfinished(state, run_id: str) -> bool:
    if not RUN_ID.fullmatch(run_id):
        return False
    folder = root_of(state) / run_id
    desc = _describe(folder) if folder.is_dir() and not folder.is_symlink() else None
    if desc is None:
        return _busy(run_id)
    return desc["state"] == "running" or (
        desc["state"] in ("starting", "waiting", "paused")
        and not _stopped_by_you(state, run_id, folder))


# Returns: GET /api/entry-runs: {"runs": [{"run_id", "state", "entry", "goal", "started",
#   "outcome", "step" (where a run under way is: progress_of), "asking" (how many questions a
#   running run waits on), "pr" (its pull request as last read: run_finish.listing_pr)}]} for
#   the newest 50 host runs.
def listing(state) -> dict:
    from harness.host import runs

    out = []
    for r in runs.list_runs(root_of(state))[:50]:
        r = listed_run(state, r)
        wf = _read(Path(r["folder"]) / "host" / "workflow.json")
        entry = _entry_node(wf).get("entry") or ""
        started = _read(Path(r["folder"]).parent / UI_DIR / r["run_id"] / "started.json")
        started = started if isinstance(started, dict) else {}
        row = {"run_id": r["run_id"], "state": r["state"], "entry": entry,
               "workflow": r.get("workflow", ""), "goal": r.get("goal", ""),
               "started": r.get("started", ""),
               "outcome": str((r.get("status") or {}).get("outcome") or ""),
               # A run Haskap started in the background (its service, its scheduled jobs, a
               # setup step), listed in the sidebar's Background group with what it needs.
               "purpose": str(started.get("purpose") or ""),
               "entry_point": str(started.get("entry_point") or ""),
               "reason": str((r.get("status") or {}).get("reason") or ""),
               # The schedule a saved workflow ran on (harness.ui.workflow_schedules).
               "schedule": str((started.get("schedule") or {}).get("id") or "")}
        if row["purpose"]:
            row["entry_name"] = str((_entry_view(entry).get("entry") or {}).get("name")
                                    or entry) if entry else ""
        if r["state"] in ("running", "waiting", "paused"):
            row["step"] = progress_of(Path(r["folder"]), wf)
        if r["state"] == "running":
            # The questions its entries wait on your answers to (it waits for you then), and
            # its browser waiting for your approval of a login or a payment.
            row["asking"] = len(asking_of(Path(r["folder"])))
            if browser_approval_of(Path(r["folder"])):
                row["asking"] += 1
            # And a change Haskap would make to one of its routes, which waits while the others run.
            from harness.ui import run_changes

            row["asking"] += sum(p.get("status") == "open" and run_changes.of_a_route(p)
                                 for p in run_changes.proposals(Path(r["folder"])))
        # Its pull request as last read (the sidebar's toasts), watched while it is open.
        from harness.ui import run_finish

        pr = run_finish.listing_pr(Path(r["folder"]))
        if pr:
            row["pr"] = pr
        run_finish.ensure(state, r["run_id"], Path(r["folder"]))
        out.append(row)
    return {"runs": out}


# Returns: Where run ``folder`` (its workflow's data ``wf``) is among the steps the person
#   counts (flow_of): {"n" (the step it is on, from 1), "of"}; n is 0 before any started.
def progress_of(folder: Path, wf) -> dict:
    return _STEPS.progress_of(folder, wf)


# ------------------------------------------------------------------ the person's actions

# Gives the person's decision to a run waiting for it (POST /api/entry-runs/<id>/decide).
# Returns: (202, {"ok"}) once `harness host resume --decision` started; (400 | 404 | 409,
#   {"error"}) when refused.
def decide(state, run_id: str, body: dict) -> tuple[int, dict]:
    code, v = view(state, run_id)
    if code != 200:
        return code, v
    decision = (body or {}).get("decision") if isinstance(body, dict) else None
    if decision not in ("approve", "revise", "reject"):
        return 400, {"error": tr("Choose approve, ask for changes, or reject.")}
    note = (body or {}).get("note")
    note = note.strip()[:MAX_NOTE] if isinstance(note, str) else ""
    if decision == "revise" and not note:
        return 400, {"error": tr("Say what to change.")}
    if not v["can"]["decide"]:
        return 409, {"error": tr("This run is not waiting for your decision now.")}
    if decision == "revise" and not v["can"].get("revise"):
        return 409, {"error": tr("This workflow can’t take changes at this step, or its rounds "
                                 "of changes are used up: approve it or reject it.")}
    with _LOCK:
        again = ("decide" in {k for r, k in _STARTING if r == run_id}) or _alive(run_id, "decide")
    if again:
        return 409, {"error": tr("Haskap is still acting on your last choice for this run.")}
    _decided(state, run_id, decision, note)
    if decision == "approve":
        # Approve on the run's last decision opens its pull request once the change is on its
        # branch, as the person's settings say (harness.ui.run_finish).
        from harness.ui import run_finish

        run_finish.approved(state, run_id, v)
    try:
        _spawn(state, run_id, _host_argv(state, "resume", run_id, "--decision", decision,
                                         "--note", note), "decide")
    except AlreadyRunning:
        return 409, {"error": tr("Haskap is still acting on your last choice for this run.")}
    return 202, {"ok": True}


# Keeps the person's decision on run_id and the reason they typed in this window's folder for
# it (decisions.jsonl), so project memory keeps it with the reason: written by
# harness.memory.harvest, which pairs it with the host's own record of the decision.
def _decided(state, run_id: str, decision: str, note: str) -> None:
    from harness.memory import harvest

    harvest.record_decision(_ui_dir(state, run_id) / "decisions.jsonl", decision, note)


# Answers what a running run's browser waits for (POST /api/entry-runs/<id>/approve-action,
# body {"id", "decision": "approve" | "decline"}), the way `harness host approve-action` does
# (harness.entries.browser_approval): only this, the person's own answer, lets it go on.
# Returns: (200, {"ok", "words"}) or (400 | 404 | 409, {"error"}).
def approve_action(state, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.entries import browser_approval

    code, v = view(state, run_id)
    if code != 200:
        return code, v
    if not v.get("browser_approval"):
        return 409, {"error": tr("This run's browser is not waiting for your approval.")}
    decision = str((body or {}).get("decision") or "") if isinstance(body, dict) else ""
    try:
        browser_approval.answer(root_of(state) / run_id, str((body or {}).get("id") or ""),
                                decision, by="owner")
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"ok": True, "words": (tr("Approved: the browser goes on with it.")
                                       if decision == "approve"
                                       else tr("Declined: nothing was sent, and the browser goes "
                                               "on without it."))}


# Answers a question the run's entry asked you (POST /api/entry-runs/<id>/answer, body {"id",
# "choice": its index or null, "answer": your words (a note to a choice, or your own answer)}),
# the way `harness host answer` does (harness.entries.ask_person): the entry is given it and
# goes on (unless you paused the run too).
# Returns: (200, {"ok", "words"}) or (400 | 404 | 409, {"error"}).
def answer_question(state, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.entries import ask_person

    code, v = view(state, run_id)
    if code != 200:
        return code, v
    body = body if isinstance(body, dict) else {}
    qid = str(body.get("id") or "")
    if not any(q["id"] == qid for q in v.get("asking") or ()):
        return 409, {"error": tr("This run is not waiting for an answer to that question.")}
    choice = body.get("choice")
    if choice is not None and (isinstance(choice, bool) or not isinstance(choice, int)):
        return 400, {"error": tr("Choose one of the question's choices.")}
    try:
        ask_person.answer(root_of(state) / run_id, qid, str(body.get("answer") or ""), choice,
                          by="owner")
    except ValueError as exc:
        why = str(exc)
        return 400, {"error": why[:1].upper() + why[1:] + "."}
    return 200, {"ok": True, "words": (tr("Sent. It goes on when you resume the run.")
                                       if v.get("pause_asked") else tr("Sent. It goes on now."))}


# Asks a running run to pause before its next step (POST /api/entry-runs/<id>/pause), the
# way `harness host pause` does (harness.runtime.pause_request: the host honours it
# between steps). Returns: (200, {"ok", "words"}) or (404 | 409, {"error"}).
def pause(state, run_id: str) -> tuple[int, dict]:
    from harness.runtime import pause_request

    code, v = view(state, run_id)
    if code != 200:
        return code, v
    if not v["can"]["pause"]:
        return 409, {"error": tr("This run is not running now.")}
    pause_request.request_pause(root_of(state) / run_id)
    return 200, {"ok": True, "words": tr("It pauses when the step running now ends.")}


# Resumes a paused, interrupted or stopped run (POST /api/entry-runs/<id>/resume), with a new
# spending limit when given (body {"max_usd"}). Returns: (202, {"ok"}) or (400 | 404 | 409,
# {"error"}).
def resume(state, run_id: str, body: dict) -> tuple[int, dict]:
    code, v = view(state, run_id)
    if code != 200:
        return code, v
    if not v["can"]["resume"]:
        return 409, {"error": tr("This run cannot be resumed now.")}
    given = (body or {}).get("max_usd") if isinstance(body, dict) else None
    extra: list[str] = []
    if given not in (None, ""):
        usd, why = _usd(given)
        if usd is None:
            return _both(400, why)
        extra = ["--max-usd", f"{usd:g}"]
    chosen = str((body or {}).get("compute") or "") if isinstance(body, dict) else ""
    if chosen:
        where = next((c for c in v.get("compute") or [] if c["id"] == chosen), None)
        if where is None or not where["startable"]:
            return 400, {"error": (where or {}).get("why") or "Choose where it runs."}
        extra += ["--machine", chosen if where["kind"] == "machine" else "local"]
    try:
        _spawn(state, run_id, _host_argv(state, "resume", run_id, *extra), "resume")
    except AlreadyRunning:
        return 409, {"error": tr("Haskap is already resuming this run.")}
    # (A change to the plan it was asked about and not answered: the plan was kept.)
    from harness.ui import run_changes

    run_changes.close_open(root_of(state) / run_id)
    return 202, {"ok": True}


# Returns: harness.host.runs.describe of folder, with "running" only while the recorded pid is the
#   process driving that run (_drives): a pid the run recorded whose process ended and whose
#   number another process took is not the run's, so the run reads as its status says (else
#   interrupted), with no pid. Nothing is held for that process, and nothing signals it.
def _describe(folder: Path) -> dict | None:
    from harness.host import runs

    d = runs.describe(folder)
    if d is None or d.get("state") != "running":
        return _starting(d)
    pid = d.get("pid")
    if pid and _drives(int(pid), Path(folder).name):
        return d
    said = (d.get("status") or {}).get("status")
    return _starting({**d, "state": said if said in ("waiting", "paused", "ended")
                      else "interrupted", "pid": None})


# A run this backend has just started reads as "interrupted" to runs.describe for its first
# seconds: its folder is made before its process writes host/live.json, and host/status.json
# only when it stops. While the process this backend started for it is still alive and it has
# no status yet, it is "starting" (an in-progress mark, never a failed one).
# Returns: ``d`` with state "starting" in that case, else ``d`` unchanged.
def _starting(d: dict | None) -> dict | None:
    if (d is None or d.get("state") != "interrupted" or (d.get("status") or {}).get("status")
            or not _busy(str(d.get("run_id") or ""))):
        return d
    return {**d, "state": "starting"}


# Returns: A list_runs row with the same live process, startup and Stop checks for
#   the recent runs list and the notification watcher.
def listed_run(state, row: dict) -> dict:
    folder = Path(row["folder"])
    if row["state"] == "running":
        row = _describe(folder) or row
    else:
        row = _starting(row)
    if row["state"] != "running" and _stopped_by_you(state, row["run_id"], folder):
        return {**row, "state": "stopped"}
    return row


# Returns: True when process pid is `harness host` driving run_id (its command line says so).
def _drives(pid: int, run_id: str) -> bool:
    try:
        if sys.platform == "darwin":
            # No /proc on the Mac: its argv comes from KERN_PROCARGS2.
            from harness.platform.macos import macos_process

            argv = macos_process.args_environment(int(pid))[0]
        elif sys.platform == "win32":
            # No /proc on Windows: its command line, split as Windows' programs split it, each
            # backslash made "/" (by split and join: tests/ui/test_ui.py takes any replace()
            # here for a file being replaced).
            from harness.platform.windows import windows_process

            argv = ["/".join(a.split("\\")).encode() for a in windows_process.argv(int(pid))]
        else:
            argv = Path(f"/proc/{int(pid)}/cmdline").read_bytes().split(b"\0")
    except (OSError, ValueError):
        return False
    return b"host" in argv and (run_id.encode() in argv
                                or any(a.endswith(f"/{run_id}/workflow.json".encode())
                                       for a in argv))


# Stops a running run (POST /api/entry-runs/<id>/stop): ends the process driving it and
# everything under it (its entry's whole sandbox), as Stop ends a run's process tree
# (harness.runtime.run_control.end_tree), once per process whichever window asks, and notes
# when in this window's folder. Its records stay; resuming runs the step that was stopped again.
# Returns: (202, {"ok"}); (200, {"ok", "already_stopping"}) while an earlier Stop of the same
#   process is ending it (nothing is sent again); or (404 | 409, {"error"}).
def stop(state, run_id: str) -> tuple[int, dict]:
    from harness.runtime import run_control

    code, v = view(state, run_id)
    if code != 200:
        return code, v
    if not v["can"]["stop"]:
        return 409, {"error": tr("This run is not running now.")}

    pid = (_describe(root_of(state) / run_id) or {}).get("pid")
    ident = run_control.identify(int(pid)) if pid else None
    if ident is None or not _drives(int(pid), run_id):
        return 409, {"error": tr("The process running it could not be identified, so nothing "
                                 "was stopped.")}
    # Once only, whichever window asks: the first Stop of this process (its pid and start time)
    # takes the claim, made atomically beside the run, and ends its tree; a Stop while that is
    # still ending sends nothing and says so.
    from harness.host import run_files

    if not run_files.claim(_ui_dir(state, run_id) / f"stopping-{ident.pid}-{ident.start}"):
        return 200, {"ok": True, "already_stopping": True,
                     "words": tr("It is already stopping.")}
    _write(_ui_dir(state, run_id) / "stopped.json", {"at": time.time(), "pid": int(pid)})
    threading.Thread(target=run_control.end_tree, args=(ident,),
                     kwargs={"deadline": time.time() + 10, "leader": True},
                     name=f"stop-{run_id}", daemon=True).start()
    return 202, {"ok": True}


# ------------------------------------------------------------------ publishing to GitHub

# Returns: (status, GET /api/entry-runs/<id>/publish): {"publish" (harness.host.publish.view),
#   "live" (the pull request as GitHub reports it now, with every merge precondition for
#   method: harness.host.publish.live; null before one is opened), "live_error"}.
def publish_status(state, run_id: str, method: str = "") -> tuple[int, dict]:
    from harness.github.client import GitHubError
    from harness.host import publish

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    out = {"publish": _publish_view(state, folder), "live": None, "live_error": ""}
    if (out["publish"] or {}).get("pr"):
        try:
            out["live"] = publish.live(folder, state._client(), method=method,
                                       git_base=_git_base(state))
        except GitHubError as exc:
            out["live_error"] = str(exc)
    return 200, out


# Carries out one publishing step the person asked for (POST /api/entry-runs/<id>/publish),
# on the connected GitHub account (UIState._client and its token), only for a run that is not
# running and whose change was approved; nothing is done for a step it does not confirm.
# Returns: (200, {"ok", "words", "publish"}) once done; (400 | 404 | 409, {"error",
#   "recovery", "kind"}) when refused (nothing was sent for that step).
def publish_step(state, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.github.auth import TokenPlacementError, load_token
    from harness.github.client import GitHubError
    from harness.host import publish

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    with _LOCK:
        again = ("decide" in {k for r, k in _STARTING if r == run_id}) or _alive(run_id, "decide")
    if again:
        return 409, {"error": tr("Haskap is still acting on your last choice for this run.")}
    try:
        client = state._client()
        token, _source = load_token()
    except (GitHubError, TokenPlacementError) as exc:
        return 409, {"error": str(exc), "kind": getattr(exc, "kind", "auth"),
                     "recovery": getattr(exc, "recovery", "") or tr("connect GitHub, then retry")}
    if not token:
        return 409, {"error": tr("GitHub is not connected."), "kind": "auth",
                     "recovery": tr("connect GitHub (Choose a repository → Connect GitHub)")}
    body = body if isinstance(body, dict) else {}
    if body.get("action") == "merge":
        # The workflow the person chose to run before this repository's merges.
        from harness.ui import before_merge, run_finish

        held = before_merge.holds(run_finish._pr_rec(folder) or {}, publish.watched(folder))
        if held:
            return 409, {"error": tr("“{name}” has to finish on this change before it is merged.",
                                     name=held), "kind": "before_merge"}
    if body.get("action") in ("push", "open_pr"):
        # The commit carries a message about the change (drafted once, kept for a retry).
        from harness.host import change_message

        with contextlib.suppress(Exception):    # none drafted: the plain one
            change_message.ensure(state, folder)
    try:
        res = publish.act(folder, body, client=client,
                          token=token, git_base=_git_base(state), by="the person")
    except GitHubError as exc:
        return (400 if exc.kind == "input" else 409), {
            "error": str(exc), "kind": exc.kind, "recovery": exc.recovery}
    act = res["action"]
    if act in ("push", "open_pr"):
        from harness.ui import go_back

        go_back.handed_on(state, run_id, folder)
    words = tr("Pushed to GitHub.") if act == "push" else tr("The pull request is open.") \
        if act == "open_pr" else tr("It is ready for review.") if act == "mark_ready" \
        else tr("Merged.") if act == "merge" else {}[act]
    return 200, {"ok": True, "words": tr("{done} (already done)", done=words)
                 if res["repeated"] else words, "publish": res["view"]}


# ------------------------------------------------------------------ routes

_RUN = re.compile(r"^/api/entry-runs/([^/]+)(?:/(decide|pause|resume|stop|publish|"
                  r"approve-action|answer|live|deliverables|change|steer|hold|graph|propose|"
                  r"proposal|site|back))?$")


# What each node of a host workflow is called when it has run, by how it ended.
_NODE_STATE = {"completed": "completed", "passed": "completed", "accept": "completed",
               "failed": "failed", "stopped": "stopped", "reject": "failed",
               "revise": "completed", "cannot_verify": "warning"}


# Returns: One "What it is doing now" line ``x`` (harness.entries.signals.now), as the details panel shows it. Model
#   requests in a row to the same model are one line ("Asking gpt-6-luna · 3 requests · 1,200 tokens in, 300 out")
#   instead of one near-identical line per request.
def _doing_line(x: dict) -> str:
    if "model" not in x:
        return x["text"]
    out = tr_n(x["n"], "Asking {model} · {n} request", "Asking {model} · {n} requests",
               model=x["model"] or tr("the model"))
    if x["tin"] or x["tout"]:
        out = tr("{doing} · {tokens_in} tokens in, {tokens_out} out", doing=out,
                 tokens_in=f"{x['tin']:,}", tokens_out=f"{x['tout']:,}")
    return tr("{doing} · the last one was refused", doing=out) if x["refused"] else out


# Returns: (status, GET /api/entry-runs/<id>/graph): the run's workflow drawn as its plan was
#   (harness.ui.plan_graph.of_workflow), live: each step's state from its records (working,
#   completed, failed, waiting for you), each entry's own steps as its live signals follow them
#   (harness.entries.signals), and on each card what it is doing now (its latest signals, in
#   ``detail``) and what it has made so far (``result``), shown in the graph's details panel
#   with each step's details (``details``: its time, machine, model, spend, tool, inputs and
#   outputs, and why a setting is what it is: harness.ui.step_details). With ``version`` (an
#   earlier version of the run's plan, harness.ui.run_changes.versions' "n"): that plan as it was.
def run_graph(state, run_id: str, version: int | None = None) -> tuple[int, dict]:
    from harness.entries import signals
    from harness.host import deliverables as dv
    from harness.host import step_time
    from harness.host import workflow as hw
    from harness.ui import plan_graph

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    wf = _read(folder / "host" / "workflow.json")
    if not isinstance(wf, dict):
        return 404, {"error": tr("This run has no workflow yet.")}
    if version is not None:
        from harness.ui import run_changes

        was = run_changes.workflow_of(folder, version)
        return (200, plan_graph.of_workflow(was)) if was is not None \
            else (404, {"error": tr("That version of the plan is not kept.")})
    from harness.ui import race_view

    live = signals.now(folder)
    states: dict[str, str] = {}
    rows = _STEPS.rows(folder)
    tries = hw.attempts(wf)
    back, again = plan_graph.sent_back(wf, race_view.folded(rows, wf))
    again |= {a for a in tries if hw.step_of(tries, a) in again}
    # (What is done again and has not begun again yet stands ahead, not finished.)
    for r in rows:
        if r.get("event") == "host_step" and str(r.get("node")) not in again:
            states[str(r.get("node"))] = _NODE_STATE.get(str(r.get("outcome")), "completed")
    for node, s in live["steps"].items():
        if node in again:
            continue
        states[node] = "working" if s["state"] == "working" else _NODE_STATE.get(s["state"], s["state"])
    for r in rows:
        if r.get("event") == "host_step" and r.get("status") == "skipped" and str(r.get("node")) not in again:
            states[str(r.get("node"))] = "skipped"
        elif r.get("event") == "adapter_started" and states.get(str(r.get("state"))) == "skipped":
            states[str(r.get("state"))] = "working"
    status = (_describe(folder) or {}).get("status") or {}
    if status.get("status") == "waiting" and status.get("node"):
        states[str(status["node"])] = "waiting"
    if not states:
        states = {str(wf.get("start") or ""): "planned"}
    # (A step two agents try is at work while they are, and until one is picked.)
    on = (_describe(folder) or {}).get("state") == "running"
    races = race_view.of_run(folder, wf, rows, on, (_describe(folder) or {}).get("model", ""))
    races = {nid: race for nid, race in races.items() if nid not in again}
    for nid, race in races.items():
        if states.get(nid) != "waiting":
            states[nid] = race_view.step_state(race) or states.get(nid, "")
    states.update(race_view.states(races))
    # (A route's work is merged, or its conflict settled, before its routes node has ended.)
    for r in rows:
        if r.get("event") == "host_route" and r.get("status") in ("merged", "conflict") and on \
                and str(r.get("node")) not in again:
            states.setdefault(str(r.get("node")), "working")
    held = _held_steps(wf, rows, states) if on else {}
    states |= dict.fromkeys(held, "queued")
    settings = _read(folder / "host" / "run.json")
    g = plan_graph.of_workflow(wf, states, _route_states([r for r in rows if str(r.get("node")) not in again], on),
                               modifiers=(settings if isinstance(settings, dict) else {}).get("modifiers"),
                               races=races, model=(_describe(folder) or {}).get("model", ""))
    g["sent_back"] = [{k: "wf:" + x for k, x in b.items()} for b in back]
    dgroups = dv.of_run(folder)["groups"]
    made = {d["node"]: d for grp in dgroups for d in grp["deliverables"]}
    recent = live["doing"]
    times = _times_run(rows)
    for n in g["nodes"]:
        node = n["id"][3:]
        step = live["steps"].get(node) or {}
        for x in n.get("own") or []:
            x["state"] = (step.get("own") or {}).get(x["id"], x["state"])
        # (Where routes come together: the agent that settles a conflict is that step's.)
        lines = [_doing_line(x) for x in recent.get(node) or recent.get(node + "-merge", [])]
        if lines and n["state"] not in ("completed", "planned", "skipped"):
            n["detail"] = tr("What it is doing now:") + "\n" + "\n".join(lines)
        if n["state"] == "queued":
            n["detail"] = held.get(node, "")
        if n["state"] == "working":
            own = next((x["label"] for x in n.get("own") or [] if x["id"] == step.get("current")), "")
            n["now"] = own or (lines[-1] if lines else "")
        n["round"] = 0 if n.get("attempt") else times.get(node, 0) + (1 if n["state"] in ("working", "waiting") else 0)
        d = made.get(node)
        if d and d["items"]:
            n["result"] = (tr("{n} {kind} so far", n=len(d["items"]), kind=d["kind_name"].lower()) if d["set"]
                           else f"{d['name']}: {d['items'][-1]['name']}")
    # What each step shows when it is clicked (harness.ui.step_details): read on every poll, so
    # the details of the step working now follow it.
    from harness.ui import step_details

    step_details.add(g, folder=folder, wf=hw.with_attempts(wf), audit=rows, live=live, states=states,
                     groups=dgroups, root=root_of(state),
                     cid=(_plan_of(_read(_ui_dir(state, run_id) / "started.json"))
                          or {}).get("conversation", ""))
    # (What a step two agents try took is from the first attempt's start to the end of the race.)
    for nid, race in races.items():
        card = next((n for n in g["nodes"] if n["id"] == "wf:" + nid), {})
        card.pop("details", None)
        began = min((n["start"] for n in g["nodes"] if n.get("start") and n["id"][3:] in {
            a["node"] for a in race["attempts"]}), default="")
        ended = max((str(r.get("ts") or "") for r in rows if r.get("event") == "host_step"
                     and r.get("node") == nid), default="") if race["state"] == "decided" else ""
        a, b = step_time.epoch(began), step_time.epoch(ended)
        card.update(start=began, end=ended, elapsed_s=round(b - a, 1) if a is not None and b is not None else None)
    st = (_describe(folder) or {}).get("state", "")
    # The cards of steps that finished offer going back to them (their "back": the step).
    from harness.ui import go_back

    can = go_back.offered(rows, "running" if _busy(run_id) else st, wf)
    for n in g["nodes"]:
        if n["id"][3:] in can:
            n["back"] = n["id"][3:]
        if n.get("attempt") and n["attempt"]["step"] not in can:
            n["attempt"]["take"] = False
    done = st == "ended" and status.get("outcome") == "completed"
    if done:
        g["nodes"][-1]["state"] = "completed"       # (Its Deliverables.)
    g["run"] = {**g["run"], "running": st == "running", "status": st or "running",
                "phase": "completed" if done else st or "running",
                "label": entryrun_words(st), "preview": False}
    g["did"] = _did(folder, back, st)
    _ways(folder, wf, g["nodes"], st, settings if isinstance(settings, dict) else {})
    return 200, g


# Returns: What Haskap did between the steps of the run in ``folder`` (now in ``state``), from its own records,
#   the oldest first, for the graph's lines: [{"kind" (note: it passed one on | yours: a note of the person's is
#   on its way or given | plan: it changed the plan | stop: it stopped the run | hold: it waits for the person |
#   back: work was sent back | now: it looks at it), "after" or "before" (the card the line leaves or leads
#   to), "text" (the note, or why)}]. ``back`` is what was sent back (plan_graph.sent_back).
def _did(folder: Path, back: list[dict], state: str) -> list[dict]:
    from harness.entries import steering
    from harness.host import live_driving, step_time
    from harness.ui import run_changes

    asked = {p.get("id"): p for p in run_changes.proposals_shown(folder)}
    out: list[tuple[float, dict]] = []
    for r in live_driving.rows(folder):
        at, kind = "wf:" + str(r.get("at") or ""), r.get("kind")
        if kind == "note":
            # (To the step it looked at while that worked, else to the one after it.)
            where = {"before": at} if r.get("to") == r.get("at") else {"after": at}
            out.append((float(r.get("ts") or 0), {"kind": "note", **where, "text": str(r.get("note") or "")}))
        elif kind in ("plan", "stop") and r.get("id") in asked:
            p = asked[r["id"]]
            now = kind if p.get("status") == "approved" else "hold" if p.get("status") == "open" else ""
            if now:
                out.append((float(r.get("ts") or 0), {"kind": now, "after": at, "text": str(p.get("why") or "")}))
    for where in (steering.PENDING, steering.TAKEN, steering.DELIVERED):
        out += [(step_time.epoch(n.get("posted")) or 0.0,
                 {"kind": "yours", "before": "wf:" + str(n["step"]), "text": str(n.get("text") or "")})
                for n in steering.notes(folder, where) if n.get("by") == "person" and n.get("step")]
    out.sort(key=lambda x: x[0])
    did = [x for _at, x in out]
    # (Sent back: the latest of each, once.)
    did += [{"kind": "back", "after": "wf:" + b["from"], "to": "wf:" + b["to"], "text": ""}
            for i, b in enumerate(back) if b not in back[i + 1:]]
    if state in ("running", "paused", "waiting"):
        did += [{"kind": "hold", "before": "wf:" + step, "text": str(h.get("why") or "")}
                for step, h in steering.holds(folder).items()]
    if state == "running":
        did += [{"kind": "now", "after": "wf:" + at, "text": ""} for at in live_driving.looks(folder) if at]
    return did


# Says on each card of ``nodes`` (the graph of the run in ``folder``, now in ``state``) what the person can do on
#   the line into it ("can"): "note" (leave it one: steer_folder's rules, where one reaches it on its connection), "hold"
#   (stop before it) while it has not started; "held", that it is held now; and "add", that a step can be put in
#   after it. ``settings`` are the run's (its model).
def _ways(folder: Path, wf: dict, nodes: list[dict], state: str, settings: dict) -> None:
    from harness.entries import injection, registry, steering, support

    if state not in ("running", "paused", "waiting"):
        return
    steps = {str(n.get("id")): n for n in wf.get("nodes") or () if n.get("type") in ("entry", "agent", "extracted")}
    held = steering.holds(folder)
    for n in nodes:
        step = steps.get(n["id"][3:])
        if step is None or n.get("attempt"):
            continue
        ahead = n["state"] in ("planned", "queued")
        e = registry.get(str(step.get("entry") or step.get("agent") or ""))
        ref = ((n.get("details") or {}).get("model") or {}).get("ref") or step.get("model") or settings.get("model")
        route = str(ref or "").split("/", 1)[0]
        note = ahead and (e is None or bool(injection.running_delivery(e.manifest, support.connection_of(route))[0]))
        n["can"] = [*(["note"] if note else []), *(["hold"] if ahead and state == "running" else []),
                    *(["add"] if n["state"] not in ("failed", "skipped") else [])]
        if n["id"][3:] in held:
            n["held"] = True


# Returns: {step id: why it waits, in words} of the steps of workflow ``wf`` that would work now but for the
#   room other steps have on their machine, or for what another route leaves of the allowance: the next step
#   of each route last said to wait (``rows``: the run's records; ``states``: its steps' states so far).
def _held_steps(wf: dict, rows: list[dict], states: dict[str, str]) -> dict[str, str]:
    from harness.host import workflow as hw
    from harness.ui import plan_graph

    out, order = {}, hw.in_order(wf)
    for route in plan_graph.routes_of(wf):
        mine, last = set(route["nodes"]), None
        for r in rows:
            if r.get("event") == "host_route" and (r.get("node"), r.get("route")) == (route["node"], route["route"]):
                last = r
            elif r.get("event") == "adapter_started" and r.get("state") in mine:
                last = None
        # (One that stopped in the middle of a step for more of the allowance is still at that step.)
        if last is None or last.get("status") not in ("waiting", "share") \
                or any(states.get(x) in ("working", "waiting") for x in mine):
            continue
        ahead = next((x for x in order if x in mine and states.get(x, "planned") == "planned"), "")
        if ahead:
            out[ahead] = event_words(last)
    return out


# Returns: {step id: how many times it finished} in a run with records ``rows``.
def _times_run(rows: list[dict]) -> dict[str, int]:
    out: dict[str, set] = {}
    for k, r in enumerate(rows):
        if r.get("event") == "host_step":
            out.setdefault(str(r.get("node")), set()).add(r.get("visit") or f"row {k}")
    return {k: len(v) for k, v in out.items()}


# Returns: {(routes node, route): its state on the graph} from a run's records ``rows``: what was
#   last said of each. One under way when the run stopped is left to what its steps say.
def _route_states(rows: list[dict], on: bool) -> dict[tuple[str, str], str]:
    words = {**dict.fromkeys(("started", "waiting", "share"), "working" if on else ""),
             **dict.fromkeys(("completed", "merged", "conflict", "tests_passed", "tests_failed",
                              "tests_mended", "tests_left"), "completed"),
             "failed": "failed", "stopped": "stopped"}
    out = {(str(r.get("node")), str(r.get("route"))): words.get(str(r.get("status")), "")
           for r in rows if r.get("event") == "host_route"}
    return {k: v for k, v in out.items() if v}


def entryrun_words(st: str) -> str:
    return {"running": lambda: tr("Running"), "waiting": lambda: tr("Waiting for you"),
            "paused": lambda: tr("Paused"), "ended": lambda: tr("Ended"),
            "stopped": lambda: tr("Stopped")}.get(st, st.title)()


# The run's proposals (harness.ui.run_changes): Haskap's to put an agent in after a step, to move
# a step to another machine or to give it another model, each applied only by the person.
PROPOSALS = "proposals.json"


def _proposals(folder: Path) -> list[dict]:
    from harness.ui import run_changes

    return run_changes.proposals_shown(folder)


# Haskap proposes to put the agent the person @mentioned (``handle``, one that joins
#   conversations: harness.ui.agents_page.joiners) in after the step working now, else after the
#   last entry step still to run, as a reviewer that passes the work on or sends it back at most
#   twice (harness.entries.injection.insert). The person approves or not (proposal). With
#   "kind" machine or model (and "step", "machine" or "model"), it proposes moving a step that
#   has not run yet, or giving it another model (harness.ui.run_changes).
# Returns: (201, {"proposal"}) or (400 | 404 | 409, {"error"}).
def propose(state, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.entries import signals
    from harness.ui import agents_page, run_changes

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    body = body if isinstance(body, dict) else {}
    kind = str(body.get("kind") or "agent")
    agent = None
    if kind == "agent":
        handle = str(body.get("handle") or "").lstrip("@").lower()
        agent = next((a for a in agents_page.joiners()["agents"]
                      if handle in (a["handle"].lower(), a["id"].lower(), a["name"].lower())),
                     None)
        if agent is None:
            return 400, {"error": tr("There is no agent @{handle} to put in.", handle=handle)}
    working = [k for k, s in signals.steps(folder).items() if s["state"] == "working"]
    try:
        rec = run_changes.propose(folder, kind, step=str(body.get("step") or ""), agent=agent,
                                  machine=str(body.get("machine") or ""),
                                  model=str(body.get("model") or ""),
                                  text=str(body.get("text") or "")[:MAX_NOTE],
                                  by="person", working=working)
    except run_changes.Refused as exc:
        return exc.status, {"error": said_error_text(exc)}
    return 201, {"proposal": rec}


# The person's answer to proposal ``id`` (POST .../proposal {id, decision}): Not now closes it;
#   Approve changes the run's workflow (harness.ui.run_changes.answer: an agent put in after its
#   step, a step moved to another machine or given another model), only while the run is not
#   running and that step has not run yet, so nothing already decided changes; else it says why.
#   An applied change is a decision of the person's in the ledger of the plan's conversation.
# Returns: (200, {"proposal"}) or (400 | 404 | 409, {"error"}).
#   A change to the plan Haskap proposed while it drove the run (kind plan) goes on with the run at
#   once, whatever the answer; stopping it there (kind stop) leaves it as it is. ``by``: who
#   answered ("haskap" in Full auto: harness.haskap_agents.driving).
def answer_proposal(state, run_id: str, body: dict, *, by: str = "person") -> tuple[int, dict]:
    from harness.ui import run_changes

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    body = body if isinstance(body, dict) else {}
    # (Its answer resumes the run, or stops it. One about a route's own steps does neither while the
    # routes beside it run.)
    on = (_describe(folder) or {}).get("state") == "running"
    asked = next((p for p in run_changes.proposals(folder) if p.get("id") == body.get("id")), {})
    beside = on and run_changes.of_a_route(asked)
    if asked.get("kind") in run_changes.DRIVING and not beside and not settled(run_id):
        return 409, {"error": tr("This run cannot be resumed now.")}
    try:
        rec = run_changes.answer(folder, str(body.get("id") or ""),
                                 str(body.get("decision") or ""), by)
    except run_changes.Refused as exc:
        return exc.status, {"error": said_error_text(exc)}
    plan = _plan_of(_read(_ui_dir(state, run_id) / "started.json"))
    if rec.get("status") == "approved" and plan:
        import contextlib

        # (The ledger is Haskap's notes, never a reason the change fails.)
        with contextlib.suppress(Exception):
            from harness.haskap_agents import ledger

            ledger.update(plan["conversation"], {
                "kind": "decision", "key": f"change:{run_id}:{rec['id']}", "by": by,
                "source": "change",
                "text": f"Applied to run {run_id}: {run_changes.title(rec)}"})
    if rec.get("kind") in run_changes.DRIVING and rec.get("status") != "open" and not beside:
        if rec["kind"] == "stop" and rec["status"] == "approved":
            from harness.ui import run_finish

            run_finish.act(state, run_id, {"action": "leave"})
        else:
            code, out = resume(state, run_id, {})
            if code != 202:
                return code, {**out, "proposal": rec}
    return 200, {"proposal": rec}


# Returns: The ids of the runs Haskap drives that this window started and that run now or are
#   paused (harness.haskap_agents.driving.Driver): newest first.
def driven(state) -> list[str]:
    from harness.host import live_driving

    with _LOCK:
        mine = list(_PROCS)
    # (And those an earlier Haskap started that still run: it was restarted meanwhile.)
    mine = [p.name for p in live_driving.running(root_of(state)) if p.name not in mine
            and (_describe(p) or {}).get("state") == "running"] + mine
    out = []
    for rid in reversed(mine):
        folder = run_dir(state, rid)
        if folder is None or not (_read(folder / "host" / "run.json") or {}).get("live"):
            continue
        if ((_read(folder / "host" / "status.json") or {}).get("status")) != "ended":
            out.append(rid)
    return out


# Returns: The plan run ``run_id`` was started from (_plan_of), or None.
def plan_of(state, run_id: str) -> dict | None:
    return _plan_of(_read(_ui_dir(state, run_id) / "started.json"))


# Returns: (status, GET /api/entry-runs/<id>/live): the run's live signals since cursor
#   ``after`` (harness.entries.signals.stream), with its state; or for ``want`` "newest" the last of them first
#   (signals.newest), for "notes" only {"events"} a conversation's notes are made of.
def live(state, run_id: str, after: str = "", want: str = "") -> tuple[int, dict]:
    from harness.entries import signals

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    if want == "notes":
        return 200, {"events": signals.noted(folder)}
    out = signals.newest(folder) if want == "newest" else signals.stream(folder, after)
    out["state"] = (_describe(folder) or {}).get("state", "")
    return 200, out


# Returns: (status, GET /api/entry-runs/<id>/deliverables) (harness.host.deliverables.of_run).
def deliverables(state, run_id: str) -> tuple[int, dict]:
    from harness.host import deliverables as dv

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    out = dv.of_run(folder)
    # Each item's result number, for the Results viewers (GET /api/run/<id>/result?n=).
    from harness.ui import result_view

    n_of = {r["path"]: n for n, r in enumerate(result_view.recorded(folder))}
    for g in out["groups"]:
        for d in g["deliverables"]:
            for x in [*d["items"], *(i for e in d["earlier"] for i in e["items"])]:
                if x["path"] in n_of:
                    x["n"] = n_of[x["path"]]
    return 200, out


# Returns: (status, the answer of POST /api/entry-runs/<id>/site): {node}: the address the page that step built is shown
#   at ({"url", "token"}: harness.ui.site_view); {token}: whether this browser could open it ({"seen"}).
def site(handler, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.ui import site_view

    folder = run_dir(handler.state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    if body.get("token"):
        return 200, {"seen": site_view.seen(str(body["token"]))}
    return site_view.open_site(folder, str(body.get("node") or ""), "" if not handler._is_local()
                               else handler.headers.get("Host") or "")


# Returns: (status, GET /api/entry-runs/<id>/change): its code change as a diff
#   (harness.host.deliverables.change_of), or 404.
def change(state, run_id: str, step: str = "", attempt: str = "", visit: int = 0) -> tuple[int, dict]:
    from harness.host import deliverables as dv

    folder = run_dir(state, run_id)
    if folder is None:
        return 404, {"error": tr("There is no such run.")}
    if attempt:
        from harness.ui import race_view

        got = race_view.change(folder, step, attempt, visit)
        return (200, got) if got is not None else (404, {"error": tr("That attempt changed no file.")})
    return 200, dv.change_of(folder)


# Writes the person's note for a running step (POST /api/entry-runs/<id>/steer {text, step}):
# it goes into that step's next model request (harness.entries.steering). The step is one of the
# run's own entry or agent steps: the one named, else the one working now, else the next still to
# run; never one of Haskap's checks (its reviewers take no note from the person).
# Returns: (202, {"ok", "note", "words"}) or (400 | 404 | 409, {"error"}).
def steer(state, run_id: str, body: dict) -> tuple[int, dict]:
    code, v = view(state, run_id)
    if code != 200:
        return code, v
    body = body if isinstance(body, dict) else {}
    return steer_folder(root_of(state) / run_id, str(body.get("text") or ""),
                        str(body.get("step") or ""), state_now=v["state"])


# Writes a note of the person's for a step of run ``folder`` (as steer: the step named, else the
#   one working now, else the next still to run), passed on by Haskap in its conversation
#   (harness.haskap_agents.run_tools) or from the run's own page. ``state_now`` is the run's
#   state when already read.
# Returns: (202, {"ok", "note", "words", "step"}) or (400 | 409, {"error", "error_en"}).
def steer_folder(folder: Path, text: str, step: str = "", *,
                 state_now: str = "") -> tuple[int, dict]:
    from harness.entries import signals, steering

    folder = Path(folder)
    if not state_now:
        state_now = str((_describe(folder) or {}).get("state") or "ended")
    if state_now in ("ended", "not_started"):
        return _both(409, saying("This run is not running, so there is no next request."))
    wf = _read(folder / "host" / "workflow.json") or {}
    steps = [str(n.get("id")) for n in wf.get("nodes") or []
             if n.get("type") in ("entry", "agent", "extracted")]
    from harness.host import workflow as hw

    # (An attempt at a step two agents try works for its step: a note to the step is given to both.)
    tries = hw.attempts(wf)
    working = [hw.step_of(tries, k) for k, s in signals.steps(folder).items()
               if s["state"] == "working"]
    steps += [k for k in tries if k == step]
    trail = set(((_describe(folder) or {}).get("status") or {}).get("trail") or [])
    trail |= {str(r.get("node")) for r in _STEPS.rows(folder) if r.get("event") == "host_step"}
    if step not in steps:
        named = next((str(n.get("id")) for n in wf.get("nodes") or []
                      if n.get("type") in ("entry", "agent", "extracted")
                      and str(step).lower() in (str(n.get("label") or "").lower(),
                                                str(n.get("entry") or "").lower())), "") \
            if step else ""
        step = named or next((n for n in steps if n in working), "") or next(
            (n for n in steps if n not in trail), "")
    if not step:
        return _both(409, saying("Every step of this run has run already, so no step is left "
                                 "to give a note to."))
    try:
        note = steering.post(folder, str(text or "")[:MAX_NOTE], by="person", step=step)
    except ValueError as exc:
        return 400, {"error": said_error_text(exc), "error_en": str(exc)}
    return 202, {"ok": True, "note": note, "step": step,
                 "words": tr("Haskap adds your note to its next model request, and records it.")}


# Returns: (status, {"error": the saying in the person's language (the page's), "error_en":
#   its English (what Haskap's model is told: harness.haskap_agents.run_tools)}).
def _both(status: int, said: dict) -> tuple[int, dict]:
    return status, {"error": saying_text(said), "error_en": saying_text(said, english=True)}


# Holds one step of a running run, or lets it go on (POST /api/entry-runs/<id>/hold {step,
# on}). Returns: (200, {"ok", "held"}) or (400 | 404 | 409, {"error"}).
def hold(state, run_id: str, body: dict) -> tuple[int, dict]:
    from harness.entries import steering

    code, v = view(state, run_id)
    if code != 200:
        return code, v
    body = body if isinstance(body, dict) else {}
    on = body.get("on") is not False
    if on and v["state"] != "running":
        return 409, {"error": tr("This run is not running now.")}
    try:
        steering.hold(root_of(state) / run_id, str(body.get("step") or ""), on, by="person")
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {"ok": True, "held": on}


# Returns: (status, payload) with secrets removed from the payload's text as every run page's
#   is (harness.ui.server.UIState.page_cleaned: the secret scan's shapes and every value Haskap
#   holds, the person's keys for runs included), so what a step printed (a key it showed from
#   .env, say) reaches Activity, the graph and the change as "[redacted]". Only strings change.
def _cleaned(handler, status: int, payload) -> tuple[int, object]:
    clean = getattr(handler.state, "page_cleaned", None)
    if clean is None:
        return status, payload
    session = getattr(handler, "_session_header", lambda: "")() or ""
    return status, clean(payload, session=session)


# Answers GET /api/entry-runs/<id>/live?before=: the signals before those the page has (signals.older), secrets removed
#   as in _cleaned; written as text at once, since nearly all a long run did is given so.
def _live_before(handler, run_id: str, before: str) -> None:
    from harness.entries import signals

    folder = run_dir(handler.state, run_id)
    if folder is None:
        return handler._json(404, {"error": tr("There is no such run.")})
    clean = None
    if getattr(handler.state, "page_cleaned", None) is not None:
        clean = handler.state.page_cleaner(getattr(handler, "_session_header", lambda: "")() or "")
    return handler._send(200, signals.older(folder, before, clean), "application/json")


# Answers the GETs this module owns. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path == "/api/entry-runs":
        root = root_of(handler.state)
        # (A run at work is looked at again each time: what it does now is in no one file.)
        handler._kept(lambda: _cleaned(handler, 200, listing(handler.state))[1],
                      [(root, "*/host/*"), (root, "*/host/publish/*"), (root / UI_DIR, "*/*")],
                      settled=lambda got: not any(r["state"] in ("running", "starting")
                                                  for r in got["runs"]))
        return True
    m = _RUN.match(path)
    if m and not m.group(2):
        handler._json(*_cleaned(handler, *view(handler.state, m.group(1))))
        return True
    if m and m.group(2) == "live":
        q = query if isinstance(query, dict) else {}
        after, before, want = (str((x[0] if isinstance(x, list) and x else x) or "")[:400]
                               for x in (q.get("after"), q.get("before"), q.get("want")))
        if before:
            _live_before(handler, m.group(1), before)
        else:
            handler._json(*_cleaned(handler, *live(handler.state, m.group(1), after, want)))
        return True
    if m and m.group(2) == "deliverables":
        handler._json(*_cleaned(handler, *deliverables(handler.state, m.group(1))))
        return True
    if m and m.group(2) == "change":
        q = query if isinstance(query, dict) else {}
        step, attempt, n = (str((x[0] if isinstance(x, list) and x else x) or "")
                            for x in (q.get("step"), q.get("attempt"), q.get("visit")))
        handler._json(*_cleaned(handler, *change(handler.state, m.group(1), step, attempt,
                                                 int(n) if re.fullmatch(r"\d{1,4}", n) else 0)))
        return True
    if m and m.group(2) == "graph":
        got = query.get("version") if isinstance(query, dict) else ""
        n = str((got[0] if isinstance(got, list) and got else got) or "")
        handler._json(*_cleaned(handler, *run_graph(handler.state, m.group(1),
                                                    int(n) if re.fullmatch(r"\d{1,4}", n) else None)))
        return True
    if m and m.group(2) == "back":
        from harness.ui import go_back

        q = query if isinstance(query, dict) else {}
        step, n, take = (str((x[0] if isinstance(x, list) and x else x) or "")
                         for x in (q.get("step"), q.get("visit"), q.get("take")))
        handler._json(*_cleaned(handler, *go_back.look(handler.state, m.group(1), step,
                                                       int(n) if re.fullmatch(r"\d{1,4}", n) else 0, take)))
        return True
    if m and m.group(2) in ("propose", "proposal"):
        folder = run_dir(handler.state, m.group(1))
        handler._json(*_cleaned(handler, *((200, {"proposals": _proposals(folder)}) if folder is not None
                        else (404, {"error": tr("There is no such run.")}))))
        return True
    if m and m.group(2) == "publish":
        got = query.get("method") if isinstance(query, dict) else ""
        method = (got[0] if isinstance(got, list) and got else got) or ""
        handler._json(*_cleaned(handler, *publish_status(handler.state, m.group(1),
                                      method if method in ("merge", "squash", "rebase") else "")))
        return True
    return False


# Answers the POSTs this module owns (body already parsed). Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if path == "/api/entry-runs/ahead":
        handler._json(*ahead(handler.state))
        return True
    m = _RUN.match(path)
    if m and m.group(2):
        rid, act = m.group(1), m.group(2)
        if act == "decide":
            handler._json(*decide(handler.state, rid, body))
        elif act == "pause":
            handler._json(*pause(handler.state, rid))
        elif act == "resume":
            handler._json(*resume(handler.state, rid, body))
        elif act == "publish":
            handler._json(*publish_step(handler.state, rid, body))
        elif act == "approve-action":
            handler._json(*approve_action(handler.state, rid, body))
        elif act == "answer":
            handler._json(*answer_question(handler.state, rid, body))
        elif act == "steer":
            handler._json(*steer(handler.state, rid, body))
        elif act == "hold":
            handler._json(*hold(handler.state, rid, body))
        elif act == "propose":
            handler._json(*propose(handler.state, rid, body))
        elif act == "proposal":
            handler._json(*answer_proposal(handler.state, rid, body))
        elif act == "site":
            handler._json(*site(handler, rid, body))
        elif act == "back":
            from harness.ui import go_back

            handler._json(*go_back.start(handler.state, rid, body))
        elif act in ("live", "deliverables", "change", "graph"):
            handler._json(405, {"error": tr("Read it with GET.")})
        else:
            handler._json(*stop(handler.state, rid))
        return True
    return False
