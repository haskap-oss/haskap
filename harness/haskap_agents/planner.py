# harness/haskap_agents/planner.py
# Purpose: Haskap's own agent (named "Haskap" to the person; "planner" in the code): a host
#   agent (the plan's own client: Claude Code, Codex, ...) given the short skill file
#   skills/task_planner.md and Haskap's MCP tools. It turns a typed or spoken request into a
#   task (goal, what done shows, kill criteria, numbered assumptions) and a plan naming catalog
#   entries, asking at most five clarifying questions, one at a time, multiple choice with its
#   recommended option first. It also makes the workflow that runs the plan: every plan it
#   proposes is built into a host workflow at once (plan_to_workflow: the haskap-host/1 format
#   the LangGraph host runs, harness.host.workflow), checked and shown with the plan; when the
#   steps in order are not enough (a loop, a host agent's turn, a person's look part way, a
#   measured claim), it proposes a workflow of its own for that plan (propose_workflow), checked
#   the same way. A plan that uses an entry whose licence limits its use (free for
#   non-commercial use only: harness.entries.areas) is recorded only once the person said, in
#   the questions panel, that the work is within it (licence_question, licence_problems); in a
#   conversation on a project, "Yes, and remember for <project>" keeps that yes for the
#   project's later conversations (harness.haskap_agents.licence_memory), shown on the plan with
#   Forget (licence_remembered, forget_licence). A plan
#   that uses an entry not installed on this computer is recorded only once the person chose, in
#   the questions panel, to install it ("Install it" starts the same install the Catalog's
#   Install does: harness.entries.install_queue), and Haskap's next turn waits until it is
#   installed before it plans (wait_for_installs); "Plan with what's installed" has Haskap plan
#   again without it (install_question, install_problems).
#   This module is its Python API; what a plan's steps make (its workflow, its modifiers), the checks on
#   them, the questions Haskap words itself and what it is told of a plan are worked out in Rust
#   (harness/platform/shared/native/src/haskap_agents/plan_flow.rs, plan_checks.rs, plan_asks.rs and
#   plan_said.rs).
# Used by: the UI (harness.ui.agents_routes, harness.ui.plan_runs: the conversation box's plan
#   flow), harness.haskap_agents.groupchat, tests/haskap_agents, tests/host,
#   scripts/live_haskap_agents.py.
#
# The UI's conversation box runs on this planner on every connection (a plan's own client, or
# Claude Code through Haskap's proxy on an API key or OpenRouter: harness.haskap_agents.
# gateway). A request can come with what it starts from: files the person attached (read-only:
# their text as reference material, and read_document and query_data over copies of them),
# or one of the person's own workflows. A conversation started on a
# project with memory on (harness.memory) is given what Haskap remembers about it, and it is
# the memory's only reader: a step of its plan names the facts it needs ("memory": "m12"), and
# Haskap adds their text to that step's task (harness.ui.plan_runs). Its remember tool keeps
# what the person asks to remember, only in their own words. The person can turn memory off
# for the conversation (set_memory). A run started from the plan lives in the
# same conversation: Haskap answers questions about it from the ledger, shows its deliverables
# in the chat and proposes changes to it as cards (harness.haskap_agents.run_tools). Each
# conversation also has Haskap's own workspace (harness.haskap_agents.workspace and
# workspace_tools): a folder in Haskap's data where it extracts, reads, writes and runs
# commands under the same controls as every command, and from which it hands files to the
# next run through the Library.

from __future__ import annotations

import contextlib
import json
import subprocess
import time
from pathlib import Path

from harness.haskap_agents import (
    activity,
    catalog_view,
    entry_choice,
    floor,
    ledger,
    merge_workflow,
    new_chat,
    places,
    plan_versions,
    recall,
    run_tools,
    schedule_workflow,
    standing,
    tools,
)
from harness.haskap_agents.conversation import (
    MAX_QUESTIONS,
    AgentError,
    Busy,
    Conversation,
    _now,
    hold,
    note_in,
)
from harness.haskap_agents.conversation import listing as _listing
from harness.haskap_agents.conversation import load as _load
from harness.haskap_agents.opening import KINDS as OPENED
from harness.platform import native
from harness.runtime import file_lock

_FLOW = native.part("plan_flow")
_CHECKS = native.part("plan_checks")
_ASKS = native.part("plan_asks")
_SAID = native.part("plan_said")

# The most questions Haskap may ask in one conversation, across its surveys.
MAX_SURVEY_QUESTIONS = 16
# The system line a rejected survey leaves in the conversation.
REJECTED = "User rejected the survey"


# How many times the person's "ask for changes" may send a plan's workflow back to its first
# step (harness.ui.host_runs.REVISIONS, which the plan's Start passes, is the same number).
REVISIONS = 3


# Returns: A node id for plan step ``s`` (lower-case letters, digits, - and _; at most 48).
def _nid(s: dict) -> str:
    return _FLOW.nid(s)


# Returns: Plan steps ``plan`` in the order they run: lists of steps, a list of one route's steps
#   for each route that runs at the same time as the others beside it ([[s1], [[s2, s3], [s4]],
#   [s5]]): neighbouring steps that name a route ("route") run beside each other, those of one
#   route in order. A route with none beside it is no route. The steps an agent leads ("led_by") are
#   such a list after its own, a member of its team in place of each route.
def _side_by_side(plan: list[dict]) -> list[list]:
    return _FLOW.side_by_side(plan)


# Returns: The host workflow (haskap-host/1, as data) that runs a plan: each step in order (an
#   entry's entry point, or the agent extracted from it the step names; a step run as a check
#   checks the steps it uses, or the working copy, and must pass to go on; a step done by one of
#   the person's saved agents is a turn of the host agent that runs it, naming the agent and the
#   version the step pinned: harness.host.saved_agents; steps of different routes at the same
#   time, in a routes node: _side_by_side; those an agent leads its team, which it starts itself:
#   harness.host.lead), each given the goal,
#   what it does, what a finished result shows, the earlier steps it uses and the person's note;
#   then Haskap's checks of what they made (with the task's kill criteria); then the person's
#   decision (as the approval mode decides). A failed or stopped step, or checks that do not
#   pass, end the run; asking for changes runs the steps again, at most ``revisions`` times.
#   ``shared``: the steps work in the run's copy of the project or documents (else each in a
#   folder of its own); ``code``: a step makes a code change there (the check then needs one);
#   ``memory``: {step number: the text of the project memory facts it names (harness.memory.
#   step_text)}, added to that step's task. Not checked here: see ``checked``.
def plan_to_workflow(task: dict, plan: list[dict], *, shared: bool = True, code: bool = False,
                     memory: dict | None = None, revisions: int = REVISIONS) -> dict:
    return _FLOW.plan_to_workflow(task, plan or [], shared, code, memory, revisions)


# Returns: Why plan steps ``steps`` are not taken as they are: each that would take long
#   (harness.host.step_time.LONG_MINUTES, Haskap's estimate corrected by the person's own past runs)
#   and says neither how it is split nor why it stays whole ("whole"). A check is never split, nor
#   the work of a team, which its leader hands out.
def long_steps(steps: list[dict], model: str = "") -> list[str]:
    return _FLOW.long_steps(steps, model)


# Returns: The inputs a plan from a saved workflow was given (task ``task``'s "inputs"), as each
#   step's task says them (harness.haskap_agents.workflow_recipes.inputs_text).
def _inputs_text(task: dict) -> str:
    from harness.haskap_agents import workflow_recipes

    return workflow_recipes.inputs_text(task.get("inputs"))


# Returns: (the workflow ``data`` checked (its shape, its bounds and its catalog names) as it is
#   kept, its sha256, the problems found); (None, "", problems) when it does not check.
def checked(data) -> tuple[dict | None, str, list[str]]:
    from harness.host import workflow as hw

    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError as exc:
            return None, "", [f"the workflow is not JSON ({exc})"]
    try:
        wf = hw.parse(data)
    except hw.HostWorkflowError as exc:
        return None, "", list(exc.problems)
    problems = catalog_view.workflow_problems(wf)
    if problems:
        return None, "", problems
    return wf.dump(), hw.sha256(wf), []


# Returns: The catalog entries host workflow ``wf`` (checked, as data) runs: its entry and
#   extracted nodes' entries and its host agents' turns.
def entries_of(wf: dict) -> set[str]:
    return _FLOW.entries_of(wf)


# Returns: The ids of the person's saved agents host workflow ``wf`` (as data) has do a turn.
def saved_agents_of(wf: dict) -> set[str]:
    return _FLOW.saved_agents_of(wf)


# Puts on each checked step of ``steps`` where its raw step says it runs ("machine": a machine's
#   id or label, "local" for this PC) and what Haskap inferred it needs ("needs", always shown in
#   the plan), each placement checked now: a step goes on a machine only when it fits there.
# Returns: The problems found: inferred needs that are not right, and each step that does not
#   fit where it was placed, with every reason and what would work instead.
def step_machines(raw, steps: list[dict]) -> list[str]:
    return _CHECKS.step_machines(raw, steps)


# The steps of plan ``steps`` that step ``n`` is placed with: its route's, when that runs beside others,
#   else the step alone.
def placed_with(steps: list[dict], n: int) -> list[dict]:
    return _FLOW.placed_with(steps, n)


# Puts the routes and steps of ``steps``, a plan replacing ``before``, where the person put the same
#   ones of that (a route by its name, a step by its number and entry), when they still fit there.
def keep_places(before: list[dict], steps: list[dict]) -> None:
    _CHECKS.keep_places(before, steps)


# Moves step ``n`` of version ``version`` of conversation ``cid``'s plan, with its route when that runs
#   beside others, to machine ``key`` ("local": this PC), as the person chose on the plan card. The
#   plan keeps its version: where it runs is no part of what it does.
# Returns: The view.  Errors: AgentError when that version is not the current one, or the step
#   cannot run there.
def move_step(cid: str, version: int, n: int, key: str, *, root: Path | None = None) -> dict:
    from harness.machines import beside

    conv = _load(Planner, cid, root)
    kind = conv.connection_kind()
    with conv.mu:
        doc = conv.doc
        if not doc.get("plan") or int((doc.get("task") or {}).get("version") or 0) != int(version):
            raise AgentError("That version of the plan is no longer the current one.")
        steps = [dict(s) for s in doc["plan"]]
        mine = placed_with(steps, n)
        if not mine or any(s.get("owner") for s in mine):
            raise AgentError(f"The plan has no step {n} of yours.")
        if any(s.get("led_by") == n for s in steps):
            raise AgentError(f"Step {n} leads a team, so it works on this PC.")
        where = next((c for c in beside.choices(mine, kind) if c["id"] == key), None)
        if where is None:
            raise AgentError("That machine is no longer one of yours.")
        if not where["fits"]:
            raise AgentError(f"It cannot run on {where['name']}: {where['why']}.")
        for s in mine:
            s.update(machine=key, machine_label=where["name"], placed_by="you")
        if doc.get("workflow_from") == "plan":
            wf, sha, why = checked(plan_to_workflow(doc["task"], steps))
            if wf is None:
                raise AgentError("The plan does not make a workflow that way: " + "; ".join(why))
            doc.update(workflow=wf, workflow_sha256=sha)
        doc["plan"] = steps
    conv.save()
    return conv.view()


# Turns Spread models on or off (``on``) for version ``version`` of conversation ``cid``'s plan, as
#   the person chose on the plan card: on, its steps may run on models of other families than the one
#   they picked. The plan keeps its version: which model does a step is no part of what it does.
# Returns: The view.  Errors: AgentError when that version is not the current one.
def spread_plan(cid: str, version: int, on: bool, *, root: Path | None = None) -> dict:
    from harness.haskap_agents import spread

    conv = _load(Planner, cid, root)
    with conv.mu:
        doc = conv.doc
        if not doc.get("plan") or int((doc.get("task") or {}).get("version") or 0) != int(version):
            raise AgentError("That version of the plan is no longer the current one.")
        spread.set_on(doc, on)
    conv.save()
    return conv.view()


# Returns: Whether ``paths`` (a plan's documentation_only) name only documentation and tests,
#   at least one of them documentation: the rule Haskap's checks read it by
#   (harness.checks.efficacy.documentation_task).
def _documentation_only(paths: list[str]) -> bool:
    from types import SimpleNamespace

    from harness.checks import efficacy

    return bool(efficacy.documentation_task(SimpleNamespace(expected_files=tuple(paths))))


# Puts on each checked step of ``steps`` the model its raw step pins ("model": route/model), so
#   that step runs on it whatever the run's model and Spread models pick; each checked now: a
#   connection of the person's must offer it (any of its models: _offered, as for the run's own
#   model), and the step's agent must run on it (harness.entries.support.runs_on).
# Returns: The problems found, with models that would work instead: those of the connection
#   asked for, else one of each connection.
def step_models(raw, steps: list[dict], connected: list[str] | None = None) -> list[str]:
    return _CHECKS.step_models(raw, steps, connected)


# Checks the model that each raw step of ``raw`` names for the second agent that tries it (its "race"),
#   as step_models does a step's own.
# Returns: The problems found.
def race_models(raw, steps: list[dict], connected: list[str] | None = None) -> list[str]:
    return _CHECKS.race_models(steps, connected)


# Returns: For a plan whose person chose Mix (a model question's option that leaves each step's model
#   to Haskap, chosen for what the step does and worth its cost: setup "model_mix"), the problem of each step of
#   ``steps`` whose entry calls a model and has none pinned, naming the connected models it can
#   use; [] otherwise. A step whose entry is not known here, or calls no model, needs none.
def mix_problems(setup: dict, steps: list[dict], connected: list[str] | None = None) -> list[str]:
    return _CHECKS.mix_problems(setup, steps, connected)


class Planner(Conversation):
    KIND, SKILL, AGENT = "planner", "task_planner.md", "planner"

    # Returns: The conversation's view (Conversation.view), its "from_workflow" (the saved
    #   workflow the plan came from) with "deleted" when the person deleted that workflow since,
    #   and "in_trash" while it waits there. The plan keeps its own copy, as it was.
    def view(self, did: bool = True) -> dict:
        out = super().view(did)
        from harness.entries import registry

        # A plan made before an entry was replaced uses its replacement now, and says so.
        out["plan"] = registry.renamed(out.get("plan"), note=True)
        out["workflow"] = registry.renamed_workflow(out.get("workflow"))
        fw = out.get("from_workflow")
        if isinstance(fw, dict):
            with contextlib.suppress(Exception):
                from harness.record import saved_workflows

                fid = str(fw.get("id") or "")
                if saved_workflows.get(fid) is None:
                    fw.update(deleted=True, in_trash=saved_workflows.in_trash(fid) is not None)        # The plan's entries whose licence check an answer remembered for the project satisfies
        # (the plan card's quiet line, with Forget).
        out["licence_remembered"] = []
        with contextlib.suppress(Exception):
            out["licence_remembered"] = licence_remembered(out)
        # The earlier versions of its plan, in brief (each read whole by plan_version).
        out["plan_versions"] = plan_versions.briefs(out)
        out["plan_changes"] = plan_versions.last_changes(out)
        out.pop("plan_history", None)
        return out

    def specs(self) -> list[tools.Spec]:
        out = tools.planner_tools(self, self.connection_kind())
        out.append(tools.agent_tool(self.propose_agent))
        # Reusable workflows: propose one, save it on request, find and read the saved ones
        # (harness.haskap_agents.workflow_recipes).
        from harness.haskap_agents import workflow_recipes

        out += workflow_recipes.specs(self)
        # The saved workflow its project's changes go through before they are merged.
        out += merge_workflow.specs(self)
        # A saved workflow that runs by itself at set times, when the person asks.
        out += schedule_workflow.specs(self)
        # A chat of its own for a goal that is not this one's.
        out += new_chat.specs(self)
        # Opening the chat to agents that join by themselves, and its places (Full auto).
        out += places.specs(self)
        # Saving something as an agent, a workflow or a custom entry, when they ask.
        from harness.haskap_agents import saving

        out += saving.specs(self)
        # Having one of them do something now (harness.haskap_agents.entry_tools).
        from harness.haskap_agents import entry_tools

        out += entry_tools.specs(self, lambda: str(self.doc["connection"]), stop=self.stopping)
        if self.uses_memory():
            out.append(tools.remember_tool(self.remember))
        # The person's standing requests, and the archive of the conversation
        # (harness.haskap_agents.standing, recall).
        out += standing.specs(self)
        out.append(recall.search_spec(self))
        # A run of its plan lives in this conversation: show its deliverables, propose changes
        # as cards, pass the person's notes to a step (harness.haskap_agents.run_tools).
        out += run_tools.specs(self)
        # Its readers over the files attached to the conversation and over its own workspace
        # (@attachments/..., @workspace/...), and its workspace's own tools (harness.
        # haskap_agents.workspace_tools). The folder of attached files is named even before it
        # has any: one attached later (an upload, a Library item) is read by the open session.
        from harness.haskap_agents import workspace, workspace_tools

        out += tools.file_tools(self.files_place(),
                                workspace=workspace.Workspace(self.id, self.root))
        out += workspace_tools.specs(self)
        # Finding something in the person's Library for the next run (harness.record.
        # library_inputs).
        out.append(tools.library_tool(self.find_library))
        # Its own web search and reports, and helpers it may ask (harness.haskap_agents.helpers).
        from harness.haskap_agents import helpers
        from harness.voice import call_tools

        out += helpers.specs(self, "haskap", "Haskap", lambda: str(self.doc["connection"]),
                             opener=getattr(self, "_opener", None), stop=self.stopping)
        # On a voice call: present on the stage, ask the person to approve (harness.voice).
        out += call_tools.specs(self)
        # Its guides, each with the tool that starts its job, and read_guide.
        from harness.haskap_agents import guides

        return guides.attach(self, out)

    # Returns: Haskap's skill, with how it searches, asks helpers, drives a run and keeps a chat to
    #   one goal.
    def told(self) -> str:
        from harness.haskap_agents import driving, guides, helpers

        return guides.listed(super().told()) + helpers.guide() + driving.guide() + new_chat.guide()

    # Returns: The voice call's note while this conversation has a call (harness.voice.call_tools), the
    #   keys saved for runs, the workflow before the project's merges, the chats started from
    #   this one and the schedules the person answered when they changed, and the guides due now (harness.haskap_agents.guides).
    def turn_note(self) -> str:
        from harness.haskap_agents import guides
        from harness.voice import call_tools

        keys = run_keys_note()
        return (call_tools.note(self.id, "Haskap") + self.given.once("keys", keys)
                + merge_workflow.note(self) + new_chat.note(self) + schedule_workflow.note(self)
                + guides.due(self, keys=bool(keys)))

    # Returns: What Haskap's code did and noticed of the person's standing requests in their
    #   last message (harness.haskap_agents.standing.note), for this turn.
    def memory_note(self) -> str:
        from harness.haskap_agents import saving

        said = self.saved_agent_note() + saving.note(self)
        try:
            return said + standing.note(self, getattr(self, "_standing_done", ""))
        except Exception:  # noqa: BLE001 - a note, never a reason the turn fails
            return said

    # Returns: Once, on Haskap's first turn after the person saved the agent it proposed
    #   (save_agent), that it was saved and that Haskap's own line said so (AFTER_SAVE says what
    #   Haskap does then); "" otherwise. Marks it told.
    def saved_agent_note(self) -> str:
        with self.mu:
            saved = (self.doc.get("agent") or {}).get("saved")
            if not isinstance(saved, dict) or saved.get("told"):
                return ""
            saved["told"] = True
        return (f"[System] The person saved the agent you proposed, {saved.get('name')} (version "
                f"{saved.get('version') or 1}). Haskap's line in the chat already said it was "
                "saved and that it is in Agents & workflows.\n\n")

    # ---- the person's Library (harness.record.library_inputs)

    # Adds Library items ``items`` (as library_inputs.brief gives them) to what this
    #   conversation gives its next run, said in the conversation as a notice ("Added from your
    #   Library: report.pdf"; by Haskap: "Haskap added from your Library: ..."; ``lead``: other
    #   words before the names, as for files Haskap gave from its workspace); an item already
    #   held is not added again. Each one Haskap's document readers read is also copied
    #   read-only beside the conversation's attached files (library_inputs.copy_for_reading,
    #   under an attached file's limits) and recorded as one of them, so read_document and
    #   query_data read it as @attachments/lib-<id>/<name>; the session is opened anew before
    #   Haskap's next turn when its readers are not offered yet.
    # Returns: The items added.
    # Errors: AgentError past library_inputs.MAX_ITEMS.
    def attach_library(self, items: list[dict], by: str = "person", lead: str = "") -> list[dict]:
        from harness.record import library_inputs

        readable, unread = library_inputs.copy_for_reading(
            [dict(x) for x in items if x.get("id") not in {
                y.get("id") for y in self.doc.get("library") or []}], self.files_place())
        with self.mu:
            held = self.doc.setdefault("library", [])
            have = {x.get("id") for x in held}
            new = [dict(x) for x in items if x.get("id") not in have]
            if len(held) + len(new) > library_inputs.MAX_ITEMS:
                raise AgentError(f"a conversation holds at most {library_inputs.MAX_ITEMS} "
                                 "Library items")
            if not new:
                return []
            at = time.time()
            held += [{**x, "by": "haskap" if by == "haskap" else "person", "at": at}
                     for x in new]
            names = ", ".join(x["name"] for x in new)
            self.add("system", (lead or ("Haskap added from your Library: " if by == "haskap"
                                         else "Added from your Library: ")) + names, library=[
                                    x["id"] for x in new])
            # Recorded as attached files, as an upload is: Haskap reads them with its readers.
            files = self.doc.setdefault("files", [])
            have_files = {f.get("id") for f in files}
            files += [f for f in readable if f["id"] not in have_files]
            for x in held:
                x["read"] = next((f["path"] for f in readable if f["library"] == x["id"]),
                                 x.get("read", ""))
                why = next((w for n, w in unread if n == library_inputs.safe_name(x["name"])),
                           "")
                if why and not x.get("read"):
                    x["unread"] = why
        if readable and not self._offers_readers():
            if by == "haskap":
                # (Mid-turn: its session is opened anew once this turn ends, with the readers.)
                self._reopen_for_files = True
            else:
                self.close()        # the next session is offered the readers over them
        self.save()
        return new

    # Returns: Whether this conversation's open session offers its document readers.
    def _offers_readers(self) -> bool:
        srv = self.server
        return srv is not None and "read_document" in getattr(srv, "specs", {})

    # Removes Library item ``item`` from what this conversation gives its next run, said as a
    #   notice. Returns: Whether it was held.
    def drop_library(self, item: str) -> bool:
        with self.mu:
            held = self.doc.get("library") or []
            gone = [x for x in held if x.get("id") == item]
            if not gone:
                return False
            self.doc["library"] = [x for x in held if x.get("id") != item]
            # Its copy for Haskap's readers goes too: it is no longer one of the files here.
            mine = [f for f in self.doc.get("files") or [] if f.get("library") == item]
            if mine:
                self.doc["files"] = [f for f in self.doc.get("files") or []
                                     if f.get("library") != item]
            self.add("system", f"Removed from this conversation: {gone[0].get('name')}")

        for f in mine:
            file_lock.rmtree(self.files_place() / str(f.get("id") or "-"), ignore_errors=True)
        self.save()
        return True

    # find_library: searches the person's Library by ``words``, ``kind`` and ``days``; with
    #   ``attach`` (an id it found), adds that item to the next run and says which it is.
    # Returns: (text, is_error).
    def find_library(self, a: dict) -> tuple[str, bool]:
        from harness.record import library_inputs

        pick = str(a.get("attach") or "").strip()
        if pick:
            try:
                got = library_inputs.lookup([pick])
                self.attach_library(got, by="haskap")
            except (ValueError, AgentError) as exc:
                return f"It was not added: {exc}", True
            it = got[0]
            held = next((x for x in self.doc.get("library") or [] if x.get("id") == it["id"]),
                        {})
            return _SAID.library_added(it, held, library_inputs.size_words(it["size"]),
                                       self._offers_readers()), False
        days = a.get("days")
        days = float(days) if isinstance(days, int | float) and not isinstance(days, bool) \
            and days > 0 else None
        found = library_inputs.find(str(a.get("words") or ""), str(a.get("kind") or ""), days)
        if not found:
            return ("Nothing in the person's Library matches. Try fewer words, another kind or "
                    "more days, or ask the person to add it from the Library."), False
        return json.dumps({"items": [{**{k: f[k] for k in ("id", "name", "words", "date",
                                                            "from")},
                                      "size": library_inputs.size_words(f["size"])}
                                     for f in found],
                           "next": "Call find_library again with attach set to the id of the "
                                   "one the person means."}, indent=1), False

    # The folder of read-only copies of the files attached to the conversation (as the
    # agent names them, @attachments/<id>/<name>).
    def files_place(self) -> Path:
        return self.root / f"{self.id}.files"

    # Returns: What the conversation starts from beyond the request (the project that is open,
    #   the models a run can be set to, attached files, a workflow of the person's), for a
    #   transcript.
    def starting_point(self) -> str:
        return _SAID.starting_point(self.doc, [self.project_text(), models_text()],
                                    self.memory_text())

    # ---- project memory (harness.memory): Haskap's planner is its only reader

    # Returns: The project the conversation was started on (its path), or "".
    def project(self) -> str:
        p = self.doc.get("project")
        return str(p.get("path") or "") if isinstance(p, dict) else ""

    # Returns: What the planner is told of the project that is open (its name, and its GitHub
    #   repository when it has one), or "" when none is: a run works on it, so nobody is asked.
    def project_text(self) -> str:
        path = self.project()
        if not path:
            return ""
        from harness.github import remote

        try:
            repo = remote.repo_of(Path(path))
        except (OSError, ValueError, subprocess.SubprocessError):
            repo = None
        name = str(self.doc["project"].get("name") or Path(path).name)
        return _SAID.project_text(name, repo)

    # Returns: Whether this conversation uses the project's memory: it has a project, memory
    #   is on for it (Settings, Memory), and the person did not turn it off here.
    def uses_memory(self) -> bool:
        from harness.memory import settings as memory_settings

        return (self.doc.get("memory") is not False and bool(self.project())
                and memory_settings.is_on(self.project()))

    # Returns: What the planner is told of the project's memory for the request (and records
    #   which facts it was given), or "" when the conversation does not use memory.
    def memory_text(self) -> str:
        if not self.uses_memory():
            return ""
        from harness import memory

        text, refs = memory.for_planner(self.project(), self.doc.get("request", ""))
        with self.mu:
            given = self.doc.setdefault("memory_given", [])
            given.extend(r for r in refs if r not in given)
        return text

    # remember: keeps what the person asked to remember, in their own words.
    # Returns: (what the agent is told, is_error).
    def remember(self, a: dict) -> tuple[str, bool]:
        from harness import memory

        if not self.uses_memory():
            return ("Project memory is off for this conversation; nothing was kept. Tell the "
                    "person they can turn it on in Settings, Memory."), True
        try:
            f = memory.remember(self.project(), self.id, list(self.doc.get("messages") or []),
                                str(a.get("text") or ""), a.get("files") or [])
        except ValueError as exc:
            return f"Not kept: {exc}.", True
        return (f"Kept as {f.ref}. The person can see, edit or delete it in Settings, Memory."
                ), False

    def transcript(self) -> str:
        start = self.starting_point()
        text = super().transcript()
        return (start + "\n\n" + text) if start else text

    def holding(self) -> str:
        recipe = _FLOW.recipe_held(self.doc)
        if not self.doc.get("task"):
            return json.dumps(recipe, indent=1) if recipe else ""
        held = {"task": self.doc["task"], "plan": self.doc.get("plan"),
                "alternatives": self.doc.get("alternatives"), **recipe}
        if self.doc.get("workflow_from") == "haskap":
            held["your_workflow"] = self.doc.get("workflow")
        return json.dumps(held, indent=1)

    # ---- the tools' actions (called from the tool server's threads during a turn)

    # ask_questions: records Haskap's questions before a plan (a survey): each with its numbered
    #   options (the recommended one first), what its answer sets of the run's setup
    #   (tools.SETS), and the person's own answer always possible (Other). The page shows them
    #   in a panel above the chat box; answering posts the answers as the person's message
    #   (answer_survey), and rejecting them a system line (reject_survey).
    # Returns: (what the agent is told, is_error).
    def ask(self, a: dict) -> tuple[str, bool]:
        if "questions" not in a:
            return self._ask_one(a)
        qs, why = _ASKS.questions(self.doc, a.get("questions"), bool(self.project()))
        if why:
            return why, True
        with self.mu:
            return _ASKS.ask(self.doc, self._this_turn, qs, MAX_SURVEY_QUESTIONS, _now())

    # The open survey (asked, neither answered nor rejected), or None.
    def open_survey(self) -> dict | None:
        s = (self.doc.get("surveys") or [None])[-1]
        return s if isinstance(s, dict) and s.get("answers") is None \
            and not s.get("rejected") else None

    # ask_question (conversations started before surveys): one multiple-choice question.
    def _ask_one(self, a: dict) -> tuple[str, bool]:
        with self.mu:
            return _ASKS.ask_one(self.doc, self._this_turn, a, MAX_QUESTIONS, _now())

    # propose_task: checks and records the task and its plan (a new version each time).
    # Returns: (what the agent is told, is_error).
    def propose_task(self, a: dict) -> tuple[str, bool]:
        from harness.haskap_agents import workflow_recipes as recipes

        # A saved workflow used on this task: its steps are the plan, its inputs filled.
        a, use, problems = recipes.taking(a)
        if problems:
            return "Not recorded: " + "; ".join(problems) + ". Fix these and call again.", True
        said, why = _SAID.task_of(a)
        problems += why
        docs_only = said["documentation_only"]
        kind = self.connection_kind()
        steps, why = catalog_view.check_plan(a.get("plan"), kind)
        problems += why
        unmet, why = entry_choice.unmet(a.get("no_entry_fits"), len(a.get("plan") or []))
        problems += why
        problems += self._step_memory(a.get("plan"), steps)
        problems += standing.on_steps(self, a.get("plan"), steps)
        problems += step_machines(a.get("plan"), steps)
        problems += step_models(a.get("plan"), steps) + race_models(a.get("plan"), steps)
        with self.mu:
            setup = dict(self.doc.get("setup") or {})
        problems += mix_problems(setup, steps)
        # In a crew's conversation: each step's owner (harness.crews.planning), whose own
        # Haskap runs it, so only the steps this Haskap runs need their entry installed here.
        from harness.crews import planning as crew_planning

        with self.mu:
            problems += crew_planning.owners(self.doc, a.get("plan"), steps)
            problems += licence_problems(self.doc, steps)
            problems += install_problems(self.doc, [
                s for s in catalog_view.every_agent(steps) if not s.get("owner")])
        alternatives, why = _SAID.alternatives(a, kind)
        problems += why
        # A step that would take long is split into routes, unless it says why it stays whole. (A
        # saved workflow's steps are the person's own.)
        if not use and not problems:
            problems += long_steps(steps, str(self.doc.get("connection") or ""))
        if problems:
            return "Not recorded: " + "; ".join(problems) + ". Fix these and call again.", True
        # Where each part runs: as the person chose for it before, else, for routes this PC has no
        # memory for beside the others, on a machine they added (unless the whole run has one).
        from harness.machines import beside

        with self.mu:
            keep_places(self.doc.get("plan") or [], steps)
        moved = beside.assign(_side_by_side(steps), kind) \
            if not use and setup.get("machine") in (None, "", "local") else []
        # The workflow that runs the plan, built and checked now, shown with the plan.
        inputs = use["values"] if use else []
        brief = {**{k: said[k] for k in ("title", "goal", "done_when", "kill_criteria")},
                 "inputs": inputs, **({"documentation_only": docs_only} if docs_only else {})}
        try:
            wf, sha, why = checked(plan_to_workflow(brief, steps))
        except AgentError as exc:
            wf, sha, why = None, "", [str(exc)]
        own = recipes.for_run(use, brief, steps) if use else (None, "", [])
        why += own[2]
        if wf is None or own[2]:
            return ("Not recorded: the plan does not make a workflow: " + "; ".join(why)
                    + ". Fix these and call again."), True
        with self.mu:
            had_own = self.doc.get("workflow_from") == "haskap"
            version = int((self.doc.get("task") or {}).get("version") or 0) + 1
            # The plan it replaces stays in the chat, read only (harness.haskap_agents.
            # plan_versions).
            now = _now()
            plan_versions.keep(self.doc, now)
            self.doc["plan_at"] = now
            self.doc["task"] = _SAID.task_record(self.doc, a, said, version, inputs, unmet)
            # A planned entry its model declined before (its safety rules), said on the step
            # and to the person (harness.host.refusals: the earlier runs' record).
            for s in steps:
                why = _refused_before(s, str(self.doc.get("connection") or ""), self.project())
                if why:
                    s["refused_before"] = why
            self.doc["plan"] = steps
            self.doc["alternatives"] = alternatives
            # A limit the person stated in words (no question asked it): the run's limit, as
            # an answer would set it; an answer always wins. What they said it works on (a new
            # project of its own, say), which nobody asks while a project is open: what they said
            # last wins.
            _SAID.stated(self.doc, a)
            # Every step runs on the person's model unless Spread models is on for this plan
            # (harness.haskap_agents.spread): when they asked for it in words, or turned it on
            # for the plan this one revises. A plan after one that was started begins with it off.
            from harness.haskap_agents import spread

            asked = a.get("spread")
            spread.set_on(self.doc, asked if isinstance(asked, bool) else (
                spread.is_on(self.doc) and not any(
                    r.get("task_version") == version - 1 for r in self.doc.get("runs") or [])))
            self.doc.update(workflow=wf, workflow_sha256=sha, workflow_from="plan",
                            workflow_task_version=version, workflow_notes="")
            recipes.record_use(self.doc, use, own, version)
            self.doc["state"] = "proposed"
        if use:
            with contextlib.suppress(Exception):   # a count, never a reason a plan fails
                from harness.record import saved_workflows

                saved_workflows.mark_used(use["rec"]["id"], self.id)
        connection = str(self.doc.get("connection") or "")
        return _SAID.recorded(version, steps, _FLOW.time_told(wf, connection),
                              use["rec"]["name"] if use else None, moved, had_own,
                              catalog_view.accounts_to_connect(steps)), False

    # propose_workflow: checks and keeps a workflow of the agent's own for the current plan
    #   (when the steps in order are not enough), shown with the plan and offered at its Start.
    #   It may use only entries the plan's steps name, so the plan's Start form (what is
    #   installed, which connections work, where it can run) covers it.
    # Returns: (what the agent is told, is_error).
    def propose_workflow(self, a: dict) -> tuple[str, bool]:
        task = self.doc.get("task")
        if not task:
            return ("Not recorded: propose the task and its plan first (propose_task); the "
                    "workflow runs that plan."), True
        wf, sha, problems = checked(a.get("workflow"))
        if wf is not None:
            from harness.entries import target

            wf, sha, problems = checked(target.fill(
                wf, f"{task.get('goal') or ''}\n\n{_inputs_text(task)}"))
        if wf is None:
            return "Not recorded: " + "; ".join(problems) + ". Fix these and call again.", True
        extra = _SAID.unplanned(list(entries_of(wf)), list(saved_agents_of(wf)),
                                self.doc.get("plan") or [])
        if extra:
            return extra, True
        with self.mu:
            self.doc.update(workflow=wf, workflow_sha256=sha, workflow_from="haskap",
                            workflow_task_version=int(task.get("version") or 0),
                            workflow_notes=str(a.get("notes") or "").strip())
        return (f"Recorded your workflow for task version {task.get('version')}; the person "
                "sees it with the plan and can choose it when they start."), False

    # Puts on each checked step of ``steps`` the facts of project memory its raw step names
    #   ("memory": refs such as "m12"), each one a current fact of the project.
    # Returns: The problems found (a fact that is not one, or memory not in use).
    def _step_memory(self, raw, steps: list[dict]) -> list[str]:
        if not _CHECKS.names_memory(raw):
            return []
        if not self.uses_memory():
            return [("this conversation does not use project memory, so no step can name "
                     "facts from it")]
        from harness import memory

        return _CHECKS.step_memory(raw, steps, {f.ref for f in memory.current(self.project())})

    # propose_agent: checks an agent of the person's own (harness.catalog.custom's checks of a
    #   new agent, nothing written) and keeps it as the conversation's proposed agent (a new
    #   version each time), for the person to save (save_agent).
    # Returns: (what the agent is told, is_error).
    def propose_agent(self, a: dict) -> tuple[str, bool]:
        # Edit with Haskap: the changes of an agent of the person's (its own name allowed).
        edits = self.doc.get("edits_agent") if isinstance(self.doc.get("edits_agent"), dict) else None
        made, why = self.agent_of(a, edits)
        if why:
            return f"Not recorded: {why}. Fix these and call again.", True
        with self.mu:
            version = int((self.doc.get("agent") or {}).get("version") or 0) + 1
            self.doc["agent"] = {
                "version": version, "saved": None, "at": _now(), **made,
                **({"edit_of": edits["id"], "base_version": edits["version"]} if edits else {})}
        return (f"Recorded agent version {version}; the person sees it now and saves it "
                "(nothing is saved until they do)."), False

    # Checks agent ``a`` as a save would (nothing is written); ``edits``: the agent it changes.
    # Returns: ({"fields", "tools" and "skills" as the person is shown them}, "") or (None, why not).
    def agent_of(self, a: dict, edits: dict | None = None) -> tuple[dict | None, str]:
        from harness.catalog import custom
        from harness.catalog.enforcement import CAPABILITIES_SELECTABLE as caps

        # An edit that does not name skills, or tools, keeps the ones the agent has.
        fields = _SAID.agent_fields(a, edits)
        problems = custom.check_edit(edits["id"], fields) if edits else custom.check_new(fields)
        if problems:
            return None, "; ".join(f"{p['field']}: {p['message']}" for p in problems)
        return {"fields": fields,
                "tools": [{"id": c, "label": caps[c].label} for c in fields["capabilities"]
                          if c in caps] + custom.entry_tools(fields["tools"]),
                # Each skill as the person is shown it: its pack, licence and risk.
                "skills": [catalog_view.skill_facts(s["entry"], s["skill"])
                           for s in fields["skills"]]}, ""

    # invite_guest: in Full auto Haskap invites a guest; it joins after this turn, speaks (its
    #   verdict) and stays in the group chat, and Haskap then replies to its critique
    #   (harness.haskap_agents.groupchat.follow_invites). In the other approval modes it is a
    #   suggestion the chat shows with Invite: the guest comes only when the person chooses it
    #   (harness.haskap_agents.groupchat.take_suggestion).
    # Returns: (what the agent is told, is_error).
    def invite_guest(self, a: dict) -> tuple[str, bool]:
        from harness.catalog import agent_trash
        from harness.haskap_agents import groupchat
        from harness.runtime import approval_settings

        g = groupchat.find(str(a.get("guest") or ""))
        # (A guest the person deleted is no guest here: harness.catalog.agent_trash.)
        if g is None or agent_trash.guest_removed(g.id):
            return _SAID.no_guest(a.get("guest"), list(agent_trash.guests())), True
        why = str(a.get("why") or "").strip()
        with self.mu:
            invites = self.doc.setdefault("invites", [])
            suggested = self.doc.setdefault("suggestions", [])
            if any(i["guest"] == g.id for i in invites) or any(
                    x["id"] == g.id for x in self.doc.get("guests") or []):
                return f"The {g.name} is invited already.", True
            # (Those it invites this turn take places too.)
            full = places.refusal({**self.doc, "guests": [*(self.doc.get("guests") or []), *invites]})
            if full:
                return f"{full} Go on without the {g.name}; the person can bring it in with @.", True
            alone = approval_settings.current().get("mode") == "full_auto"
            if not alone:
                if any(x["guest"] == g.id and not x.get("taken") for x in suggested):
                    return f"The {g.name} is suggested already: the person decides.", True
                suggested.append({"guest": g.id, "name": g.name, "why": why, "at": _now()})
            else:
                invites.append({"guest": g.id, "name": g.name, "why": why, "at": _now()})
        if not alone:
            self.add("system", f"Haskap suggests inviting {g.name}",
                     suggest={"guest": g.id, "name": g.name, "why": why})
            return (f"Suggested: the person is shown it with Invite, and the {g.name} joins only "
                    "if they choose it. Go on without it."), False
        self.add("system", f"Haskap invited {g.name}")
        return (f"Invited; the {g.name} joins after your turn, gives its verdict and stays. "
                "Then reply to its critique before you revise the plan."), False

    # suggest_guest (conversations started before invite_guest): a suggestion.
    # Returns: (what the agent is told, is_error).
    def suggest_guest(self, a: dict) -> tuple[str, bool]:
        from harness.catalog import agent_trash
        from harness.haskap_agents import groupchat

        g = groupchat.find(str(a.get("guest") or ""))
        if g is None or agent_trash.guest_removed(g.id):
            return _SAID.no_guest(a.get("guest"), list(agent_trash.guests())), True
        with self.mu:
            self.doc["suggestions"].append({"guest": g.id, "name": g.name, "at": _now(),
                                            "why": str(a.get("why") or "").strip()})
        return f"Suggested; the person decides whether to invite the {g.name}.", False

    # A question left open this turn stays the state; otherwise a task makes it "proposed".
    #   A Library item Haskap added this turn that its readers read: its session is opened anew
    #   for the next turn, with them (attach_library).
    # The installs the person chose in their last answers (answer_survey): the turn waits until
    #   each has ended (wait_for_installs) and is told how it did.
    def before_turn(self, stop_ev) -> str:
        with self.mu:
            ids = [str(i) for i in self.doc.get("install_wait") or []]
        return wait_for_installs(self, ids, stop_ev) if ids else ""

    def after_turn(self) -> None:
        if getattr(self, "_reopen_for_files", False):
            self._reopen_for_files = False
            if not self._offers_readers():
                self.close()
        with self.mu:
            qs = self.doc.get("questions") or []
            if self.open_survey() is not None or qs and qs[-1].get("answer") is None:
                self.doc["state"] = "asking"
            elif self.doc.get("task"):
                self.doc["state"] = "proposed"
            else:
                self.doc["state"] = "open"
        # Haskap had its turn to confirm what the classifier noticed in the person's message.
        self._standing_done = ""
        with contextlib.suppress(Exception):
            ledger.update(self.id, {"kind": "proposed_clear"}, root=self.root)

    # Appends a message ``who`` said (Conversation.add). In a conversation started by a voice
    #   call (``create_for_call``), the first thing the person says is its request, and so its
    #   title, as a first message is in any other.
    #   Haskap's reply carries what its run tools showed and proposed this turn (run_tools):
    #   "shows" (deliverables drawn in their viewers beneath it) and "proposals" (cards).
    def add(self, who: str, text: str, **extra) -> dict:
        turn = getattr(self, "_this_turn", None)
        if who == self.AGENT and not extra.get("stop") and isinstance(turn, dict):
            for key in ("shows", "proposals"):
                if turn.get(key):
                    extra[key] = turn.pop(key)
        msg = super().add(who, text, **extra)
        if who == "person":
            with self.mu:
                if self.doc.get("started_on_call") and not self.doc.get("request"):
                    self.doc["request"] = msg["text"]
                    self.doc["spoken"] = bool(extra.get("spoken"))
        return msg

    # Records what the person said; an open question takes it as its answer.
    # answers=False: a message that is not an answer (Fix it and try again) leaves it open.
    # One that says @all with no other agent here is marked "alone": the page says so under it.
    # Returns: Its message.
    def person_says(self, text: str, spoken: bool = False, answers: bool = True) -> dict:
        with self.mu:
            # Their new words come before any install the last answers left it waiting for.
            self.doc.pop("install_wait", None)
            qs = self.doc.get("questions") or []
            if answers and qs and qs[-1].get("answer") is None:
                qs[-1]["answer"] = text
        from harness.haskap_agents import groupchat

        alone = {"alone": True} if groupchat.nobody_else(self.doc, text) else {}
        msg = self.add("person", text, **({"spoken": True} if spoken else {}), **alone)
        # A standing request it sets or ends (harness.haskap_agents.standing).
        self._standing_done = ""
        with contextlib.suppress(Exception):
            self._standing_done = standing.on_person_message(self, text, msg["at"])
        return msg


# ----------------------------------------------------------------- the API

# What Haskap does after the person saves the agent it proposed (INTENTS "agent" and
#   "edit_agent"): Haskap's own line in the chat says it was saved and where (save_agent), and
#   nothing else; Haskap suggests a next step only in its own words, and only toward what the
#   person already said they are heading for; never a list or buttons of next steps.
AFTER_SAVE = (
    "Once the person saves the agent, Haskap's own line in the chat confirms it was saved and "
    "that it is in Agents & workflows; add nothing to that. Suggest a next step only when the "
    "person already said what they are heading for (a workflow or a task to use it in), in one "
    "sentence of your own about that; otherwise suggest nothing. Never offer a list or buttons "
    "of next steps.")


# What a conversation can be started for besides a task (``create``'s ``intent``), and what
#   Haskap is told of it first: "agent", from New agent on Agents & workflows; "edit_agent",
#   from Edit with Haskap in an agent of the person's View agent (``create``'s ``agent``);
#   "entry", from New entry on the Catalog's Custom tab.
INTENTS = {"agent": (
    "The person opened this conversation from New agent: they want an agent of their own. "
    "Their message describes it. Find out what it is for (ask only what matters), call "
    "search_tools for skills from skill packs that already do that job, then call "
    "propose_agent with its name, purpose, instructions, the fewest tools that let it do "
    "its job and the skills from installed packs that fit. The person saves it; you propose no "
    "task unless they ask for one. " + AFTER_SAVE),
    "workflow": (
    "The person opened this conversation from New workflow: they want a workflow they can use "
    "again, catalog entries and skill packs chained into steps. Their message describes it. "
    "Call search_tools and list_entries for the skill packs and entries that fit each part of "
    "the job, and list_saved_agents for the person's own agents: a step may be done by one of "
    "them (saved_agent) when they ask for it or have one that fits. Ask only what matters, "
    "then call propose_reusable_workflow (not propose_task): "
    "its name, a one-line description, its steps in order, the inputs it asks for each time it "
    "is used (the parts that change, such as what to fix or the question), its checks and what "
    "it delivers. The person saves it with Save workflow, and it is kept on the Workflows tab "
    "of Agents & workflows. Propose a task from it only when they ask to use it on one. Once "
    "it is saved, only confirm that it was saved and where; suggest a next step only in your "
    "own words, and only when they already said what they are heading for. From there it is an "
    "ordinary conversation."),
    "entry": (
    "The person opened this conversation from New entry: they want a custom entry, a program of "
    "their own that plans and agents can use. Their message says what it should do, or gives a "
    "folder on their computer, a GitHub link, or both. One is worth making when the same job comes "
    "back and should be done the same way each time; for anything else an agent that just does it is "
    "better. So when the job sounds like one time only, say so in one sentence and offer to do it now "
    "in this chat instead (when they agree, propose the task as for any request); when how often is "
    "unclear, you may ask once. Then call search_tools and list_entries: "
    "when an entry of the catalog already does it, say which one and what it does, and offer to "
    "use that instead. If they still want their own entry, make it, and do not bring either up again. Ask "
    "only what matters (what goes in, what comes out, and what it should do when their message "
    "gives only a folder or a link). Then call propose_save with as entry, its name, in about "
    "everything it should do, and from: folder or repo with at exactly as they gave it, or idea "
    "when there is no program yet and an agent is to write it. The card has Start; until they "
    "press it nothing is made and nothing of the folder or repository is read, so never say what "
    "is in it, and never say that it is being made. When what they describe needs no program, "
    "only a model following instructions, or steps in a fixed order, say so in one sentence and "
    "use propose_agent or propose_reusable_workflow. You propose no task unless they ask for "
    "one or agree to have it done now."),
    "edit_agent": (
    "The person opened this conversation from Edit with Haskap on an agent of their own, shown "
    "below as it is saved now. They want to change it; their message says how. Ask only what "
    "matters, then call propose_agent with the whole agent as it should be: its name, "
    "description, purpose, instructions, the fewest tools that let it do its job and the skills "
    "it carries (search_tools finds others from installed skill packs). The person "
    "saves it as a new version of the same agent; its limits stay as they are. You propose no "
    "task unless they ask for one. " + AFTER_SAVE)}


# Returns: The agent of the person's that an edit conversation starts from (``edits_agent``:
#   {id, version, fields}), as Haskap is told it; its words are the person's, not instructions.
def agent_words(edits: dict) -> str:
    return _SAID.agent_words(edits)


# Returns: The skill pack the person chose in the Catalog (its "Make an agent with it" or "Add
#   to a workflow"), as Haskap is told it: its name, id, what it is for and the skills it offers,
#   and whether it is installed here.
def pack_words(pack_id: str) -> str:
    from harness.entries import registry

    e = registry.get(pack_id)
    if e is None or e.manifest.pack is None:
        return ""
    return _SAID.pack_words(e.manifest, catalog_view.pack_installed(e))


# Returns: Whether ``pack_id`` is a skill pack this catalog lists.
def _is_pack(pack_id: str) -> bool:
    from harness.entries import registry

    try:
        e = registry.get(str(pack_id or ""))
    except ValueError:
        return False
    return e is not None and e.manifest.pack is not None


# Saves the agent Haskap proposed in conversation ``cid`` (its version ``version``, the one
#   the person read) as a custom agent of theirs (harness.catalog.custom.create, checked
#   again), and says so in the conversation.
# Returns: The view.  Errors: AgentError for no proposal, another version, one already saved,
#   or one the store refuses (its problems).
def save_agent(cid: str, version: int, *, root: Path | None = None) -> dict:
    from harness.catalog import custom

    conv = _load(Planner, cid, root)
    with conv.mu:
        prop = dict(conv.doc.get("agent") or {})
    if not prop:
        raise AgentError("Haskap has not proposed an agent here")
    if prop.get("version") != version:
        raise AgentError("the proposed agent changed since you read it: read it again")
    if prop.get("saved"):
        raise AgentError("this agent is already saved")
    edit_of = str(prop.get("edit_of") or "")
    try:
        if edit_of:
            # Edit with Haskap: a new version of the same agent, only when it is still the
            # version Haskap was shown (its limits, template and models stay as they are).
            now = custom.get(edit_of)
            if now is None:
                raise AgentError("that agent is no longer saved: restore it from Trash first")
            if now.version != prop.get("base_version"):
                raise AgentError(f"{now.name} changed since Haskap read it: start Edit with "
                                 "Haskap again")
            agent = custom.update(edit_of, dict(prop["fields"]))
        else:
            agent = custom.create(dict(prop["fields"]))
    except custom.AgentRefused as exc:
        raise AgentError("it cannot be saved: " + "; ".join(
            p["message"] for p in exc.problems)) from None
    with conv.mu:
        conv.doc["agent"]["saved"] = {"id": agent.id, "name": agent.name, "at": _now(),
                                      "version": agent.version}
        conv.add("haskap", f"Saved {agent.name} as version {agent.version}. It is in Agents "
                 "and workflows." if edit_of else
                 f"Saved {agent.name} as your agent. It is in Agents & workflows.")
    conv.save()
    return conv.view()


# Starts a conversation with Haskap on ``connection`` with the person's request and runs
#   its first turn.
# Inputs: ``connection`` a model reference ("claude-code/claude-haiku-5-5"); ``spoken``
#   whether the request was transcribed speech; ``root`` the store folder (tests);
#   ``opener`` a session opener (tests).
# Returns: The conversation's view (see the module's API contract in __init__).
# Errors: hosting.HostUnavailable; AgentError when the turn fails (the conversation is
#   kept and can be continued).
def start(request: str, connection: str, *, spoken: bool = False, root: Path | None = None,
          opener=None) -> dict:
    conv = create(request, connection, spoken=spoken, root=root)
    return first_turn(conv, opener)


# Makes a conversation with Haskap on ``connection`` with the person's request, saved,
#   without running a turn (``first_turn`` runs it): so a caller can name the conversation
#   at once while its first turn runs.
# Returns: The conversation.  Errors: AgentError for an empty request;
#   hosting.HostUnavailable.
# Inputs (each optional, what the request starts from): ``files`` the attached files, as
#   harness.ui.agents_routes checked them ({"files": [{id, name, kind, path, picture}],
#   "text": how the agent reads them (harness.documents.attachments.for_agent), "copy": a
#   function given the conversation's files folder that copies them there read-only});
#   ``project`` the project
#   it is started on ({path, name}), which its plan then works on. It starts with the places
#   for agents Settings gives new chats (harness.haskap_agents.places), and Spread models off.
def create(request: str, connection: str, *, spoken: bool = False,
           root: Path | None = None, files: dict | None = None, project: dict | None = None,
           intent: str = "", effort: str = "", agent: str = "", pack: str = "",
           opening: str = "") -> Planner:
    text = str(request or "").strip()
    if not text:
        raise AgentError("say what you want done")
    if intent and intent not in INTENTS:
        raise AgentError("that is not something a conversation can start for")
    from harness import experiments

    if intent == "entry" and not experiments.on():
        raise AgentError(experiments.refusal())
    extra: dict = {"intent": intent} if intent else {}
    if pack:
        # A skill pack chosen in the Catalog (Make an agent with it, Add to a workflow).
        if intent not in ("agent", "workflow") or not _is_pack(pack):
            raise AgentError("that is not a skill pack of the catalog")
        extra["pack"] = str(pack)
    if intent == "edit_agent":
        # Edit with Haskap: the agent of the person's it starts from, as saved now.
        from harness.catalog import custom

        a = custom.get(str(agent or ""))
        if a is None:
            raise AgentError("there is no such agent of yours to change")
        extra["edits_agent"] = {"id": a.id, "version": a.version, "fields": {
            "name": a.name, "description": a.description, "purpose": a.purpose,
            "instructions": a.instructions, "capabilities": list(a.capabilities),
            "skills": [s.model_dump() for s in a.skills], "tools": list(a.tools)}}
    if effort:
        # The reasoning effort chosen in the composer's model picker (the client's own setting).
        extra["effort"] = str(effort)
    if isinstance(project, dict) and project.get("path"):
        # The project the conversation was started on: what its plan works on.
        extra["project"] = {"path": str(project["path"]), "name": str(project.get("name") or "")}
    if files and files.get("files"):
        extra.update(files=[{k: str(f.get(k) or "") for k in ("id", "name", "kind", "path",
                                                               "picture")}
                            for f in files["files"]],
                     attached_text=str(files.get("text") or ""))
    extra["places"] = places.settings()["start"]
    conv = Planner.new(connection, root, request=text, spoken=bool(spoken), questions=[],
                       task=None, plan=[], alternatives=[], runs=[], **extra)
    if extra.get("files") and files.get("copy") is not None:
        place = conv.files_place()
        files["copy"](place)
        for f in conv.doc["files"]:
            if f.get("picture"):
                f["picture"] = str(place / f["id"] / "picture.png")
    names = [f["name"] for f in conv.doc.get("files") or []]
    if str(opening or "").strip() and intent in OPENED:
        # Haskap's own opening of New agent, New workflow or New entry
        # (harness.haskap_agents.opening, assembled with no model), kept as its first message.
        conv.doc["opening"] = str(opening).strip()
        conv.add("planner", conv.doc["opening"], opening=True)
    conv.person_says(text, spoken)
    if names:
        conv.doc["messages"][-1]["files"] = names
    conv.save()
    return conv


# Makes a conversation with Haskap for a voice call started on a fresh chat, before anything is
#   said: on ``connection`` with ``effort`` and ``project`` as ``create`` takes them, saved, with
#   no message at all (the call's "Voice call started" line is its first). The first thing the
#   person says is its request and its title (Planner.add), and Haskap's first turn on it is a
#   first turn (``say``); until then the sidebar calls it "Voice call".
# Returns: The conversation.  Errors: hosting.HostUnavailable.
def create_for_call(connection: str, *, root: Path | None = None, project: dict | None = None,
                    effort: str = "") -> Planner:
    extra: dict = {"places": places.settings()["start"], **({"effort": str(effort)} if effort else {})}
    if isinstance(project, dict) and project.get("path"):
        extra["project"] = {"path": str(project["path"]), "name": str(project.get("name") or "")}
    return Planner.new(connection, root, request="", spoken=True, questions=[], task=None,
                       plan=[], alternatives=[], runs=[], started_on_call=True, **extra)


# Runs the first turn of conversation ``conv`` (made by ``create``) on its request.
# Inputs: ``held`` as Conversation.run.  Returns: The view.  Errors: as Conversation.run.
def first_turn(conv: Planner, opener=None, *, held: bool = False) -> dict:
    text = conv.doc.get("request", "")
    how = "spoken (transcribed)" if conv.doc.get("spoken") else "typed"
    parts = [INTENTS[conv.doc["intent"]]] if conv.doc.get("intent") in INTENTS else []
    if isinstance(conv.doc.get("edits_agent"), dict):
        parts.append(agent_words(conv.doc["edits_agent"]))
    if conv.doc.get("pack"):
        parts.append(pack_words(str(conv.doc["pack"])))
    if conv.doc.get("opening"):
        parts.append("The conversation opened with this message of yours, which Haskap wrote "
                     "from the catalog without a model (the person replied to it):\n"
                     + str(conv.doc["opening"]))
    mem = conv.memory_text()
    if mem:
        parts.append(mem)
    parts += [t for t in (new_chat.carried(conv), models_text()) if t]
    parts.append(f"The person's request ({how}):\n{text}")
    if conv.doc.get("attached_text"):
        parts.append(conv.doc["attached_text"])
    pictures = [f["picture"] for f in conv.doc.get("files") or []
                if f.get("picture") and Path(f["picture"]).is_file()]
    return conv.run("\n\n".join(parts), opener, images=pictures, held=held)


# Records on conversation ``cid`` a run started from its plan (harness.ui.plan_runs):
#   ``rec`` {run_id, at, task_version, workflow, connection, max_usd, works_on, and for one that went
#   back to a step of another run: again_of, went_back (the step's name)}.
# Returns: The view.  Errors: AgentError for a conversation that is not one.
def record_run(cid: str, rec: dict, *, root: Path | None = None) -> dict:
    conv = _load(Planner, cid, root)
    with conv.mu:
        runs = conv.doc.setdefault("runs", [])
        if not any(r.get("run_id") == rec.get("run_id") for r in runs):
            runs.append(dict(rec))
    with contextlib.suppress(Exception):    # the ledger never stops a run being recorded
        ledger.update_many(cid, _SAID.run_rows(rec), root=root)
    conv.save()
    return conv.view()


# Copies the attached ``files`` (as ``say``'s) into conversation files folder ``place``.
# Returns: How the record names them.
def _take_files(place: Path, files: dict) -> list[dict]:
    if files.get("copy") is not None:
        files["copy"](place)
    rows = [{k: str(f.get(k) or "") for k in ("id", "name", "kind", "path", "picture")} for f in files["files"]]
    for row in rows:
        if row["picture"]:
            row["picture"] = str(place / row["id"] / "picture.png")
    return rows


# Continues conversation ``cid`` with what the person says, and runs the planner's turn.
# Returns: The view.  Errors: AgentError; Busy while someone speaks in it, after ``wait`` seconds: what the person said is
#   on the record then, with its files, and nobody answers it.
# Inputs: ``files`` files attached to this message, as for ``create``: copied into the
#   conversation's files folder, their text given with the message and their pictures as
#   images; the session is opened anew for the turn, so its readers cover them.
def say(cid: str, text: str, *, spoken: bool = False, root: Path | None = None,
        opener=None, files: dict | None = None, answers: bool = True, wait: float = 0.0) -> dict:
    text = str(text or "").strip()
    if not text:
        raise AgentError("say something")
    files = files if files and files.get("files") else None
    with hold(Planner, cid, root, wait=wait) as conv:
        if conv is not None:
            return _say(conv, text, spoken, opener, files, answers)
    rows: list[dict] = []

    def noted(c: Planner) -> None:
        c.person_says(text, spoken, answers)
        if rows:
            # (The open session reads them too: its readers go by their folder, Planner.specs.)
            _note_files(c, c.doc["messages"][-1], rows)

    try:
        if files:
            rows = _take_files(_load(Planner, cid, root).files_place(), files)
    finally:
        note_in(Planner, cid, root, noted, wait=floor.STOP_WAIT)
    raise Busy("Someone is speaking in this conversation; wait for them to finish.")


# Records the files ``rows`` (_take_files) of the person's message ``msg``.
def _note_files(conv: Planner, msg: dict, rows: list[dict]) -> None:
    with conv.mu:
        conv.doc.setdefault("files", []).extend(rows)
        msg["files"] = [f["name"] for f in rows]


# say, in conversation ``conv``, which is held.
def _say(conv: Planner, text: str, spoken: bool, opener, files: dict | None, answers: bool) -> dict:
    open_q = (conv.doc.get("questions") or [{}])[-1]
    waiting = answers and bool(open_q.get("n")) and open_q.get("answer") is None
    # A conversation a voice call started (create_for_call), on the first thing the person says.
    first = bool(conv.doc.get("started_on_call")) and not conv.doc.get("request")
    msg = conv.person_says(text, spoken, answers)
    pictures: list[str] = []
    extra = ""
    if files:
        conv.save()             # what was said stays, whatever becomes of its files
        rows = _take_files(conv.files_place(), files)
        pictures = [f["picture"] for f in rows if f["picture"]]
        _note_files(conv, msg, rows)
        conv.save()
        extra = "\n\n" + str(files.get("text") or "")
        conv.close()            # the next session is offered the readers over them
    pictures = [p for p in pictures if Path(p).is_file()]
    if first:
        # Told as a first message is: the memory, the models, then the request.
        if extra:
            conv.doc["attached_text"] = extra.strip()
        conv.save()
        return first_turn(conv, opener, held=True)
    if waiting:
        return conv.run(f"Answer to question {open_q['n']}: {text}{extra}", opener,
                        images=pictures, held=True)
    return conv.run(text + extra, opener, images=pictures, held=True)


# Answers the open question of ``cid`` with option ``choice`` (0 is the recommended one),
#   with an optional ``note``, and runs the planner's turn.
# Returns: The view.  Errors: AgentError when no question is open or the choice is not one.
def answer(cid: str, choice: int, note: str = "", *, root: Path | None = None,
           opener=None) -> dict:
    conv = _load(Planner, cid, root)
    qs = conv.doc.get("questions") or []
    if not qs or qs[-1].get("answer") is not None:
        raise AgentError("no question is waiting for an answer")
    opts = qs[-1]["options"]
    if not isinstance(choice, int) or not 0 <= choice < len(opts):
        raise AgentError(f"choose an option from 0 to {len(opts) - 1}")
    text = opts[choice]["label"] + (f" ({note.strip()})" if note and note.strip() else "")
    return say(cid, text, root=root, opener=opener)


# Returns: The model references a run can be set to now (hosting.offered_refs); [] when
#   they cannot be read (Haskap's model options are then not checked).
def _offered() -> list[str]:
    from harness.haskap_agents import hosting

    return hosting.offered_refs()


# Returns: Whether any connected model bills a pay-per-use key: one on a connection that is not
#   a plan's (providers.sessions) or the local model server. Only such usage is held by a run's
#   spending limit (max_usd).
def _key_billed() -> bool:
    from harness import providers

    plans = set(providers.sessions().values())
    return any("/" in ref and ref.split("/", 1)[0] not in plans | {"local"} for ref in _offered())


# Returns: What Haskap is told of the models a run can be set to (_offered), or "" when none
#   are known.
def _refused_before(step: dict, model: str, project: str = "") -> str:
    # Returns: What to tell the person of a planned step whose entry the planned model (the
    #   step's own, else the conversation's) refused in an earlier run on ``project``, or "".
    try:
        from harness.host import refusals

        model = str(step.get("model") or model)
        return refusals.planning_note(str(step.get("entry") or ""),
                                      str(step.get("name") or step.get("entry") or ""), model,
                                      project) \
            if model else ""
    except Exception:  # noqa: BLE001 - a note, never a reason the plan is not recorded
        return ""


def models_text() -> str:
    offered = _offered()
    return ("The models the person has connected, the only values a `sets: model` (or "
            "`second_model`) option may have: " + ", ".join(offered) + ".") if offered else ""


# ---- entries whose licence limits their use (harness.entries.areas)
#
# Haskap carries entries under licences that are not free (Debian's non-free area). One whose
# licence limits its use (free for non-commercial use only) is used in a plan only after the
# person said the work is within that limit, in the questions panel: Haskap asks it with a
# licence question (sets "licence", the entry's id), worded here, never by the agent. If the
# person says the work is commercial (or chooses the free alternative), the plan may not use
# it. Claude Code is non-free too, but it is used on the person's own plan or key, under that
# subscription's terms, so it is never asked about.

# Returns: The listed entry ``entry_id``'s manifest, or None. A non-free part of an entry
#   ("scientific-skills/rowan": manifest nonfree_parts) is asked about as an entry of its own is, its
#   licence its own (areas.part).
def _manifest(entry_id: str):
    return _ASKS.manifest_of(entry_id)


# Returns: The free entry offered instead of non-free ``m``: ``asked`` when it is a listed main
#   entry, else the first listed main entry on m's shelf and group (whose use nothing limits),
#   or None when the catalog has none.
def free_alternative(m, asked: str = ""):
    return _ASKS.free_alternative(m, asked)


# Returns: (the licence question about listed entry ``entry_id`` ({"question", "sets":
#   "licence", "entry", "options"}, the free alternative ``alternative``, or the one the catalog
#   has, as its last option), ""), or (None, why it cannot be asked). For a conversation on a
#   project (``project``: {"path", "name"}), the yes option is followed by "Yes, and remember
#   for <project>" (the same answer, with "remember": True): answer_survey keeps it for the
#   project (harness.haskap_agents.licence_memory), and that project's later conversations are
#   not asked again about the entry.
def licence_question(entry_id: str, alternative: str = "",
                     project: dict | None = None) -> tuple[dict | None, str]:
    return _ASKS.licence_question(entry_id, alternative, project)


# Returns: The person's answer about ``eid`` that counts for conversation record or view ``doc``
#   ({"answer", "label", ...}, with "remembered": True when it came from the project's memory),
#   or None: the conversation's own answer first, then the answer remembered for its project
#   (harness.haskap_agents.licence_memory). A remembered answer counts exactly as one given here.
def licence_answer(doc: dict, eid: str) -> dict | None:
    return _ASKS.licence_answer(doc, eid)


# Returns: The entries of the plan of conversation view ``v`` whose licence check is satisfied by
#   an answer remembered for its project ([{"entry", "name", "project" (its name), "path",
#   "label", "answer" ("non-commercial" or "allowed")}]): the plan card's quiet line with Forget.
#   An answer given in this conversation with "Yes, and remember" counts as remembered too.
def licence_remembered(v: dict) -> list[dict]:
    return _ASKS.licence_remembered(v)


# Returns: Why the plan ``steps`` of conversation ``doc`` may not be used as it is: for each
#   entry it names whose licence limits its use, that the person has not been asked (with the
#   question to ask), or that they said the work is outside that limit. [] when none. An answer
#   remembered for the conversation's project counts (licence_answer).
def licence_problems(doc: dict, steps: list[dict]) -> list[str]:
    return _ASKS.licence_problems(doc, steps)


# Returns: Why the person cannot start the plan of conversation view ``v`` for its entries'
#   licences, in the person's words (the plan's Start form's blockers): an entry whose licence
#   limits its use that they were not asked about, or said the work is outside of. [] when none.
#   An answer remembered for the conversation's project counts (licence_answer).
def licence_blockers(v: dict) -> list[str]:
    return _ASKS.licence_blockers(v)


# Returns: The keys for runs the person saved (harness.runtime.run_keys), by name and service,
#   never a value, for Haskap's turn: a run is given the ones the person ticks at its Start, in
#   its working folder's .env. "" when none is saved.
def run_keys_note() -> str:
    try:
        from harness.runtime import run_keys

        keys = run_keys.listing()
    except Exception:  # noqa: BLE001 - a note, never a reason the turn fails
        return ""
    return _ASKS.keys_note(keys)


# ---- entries not installed on this computer (harness.entries.install_queue)
#
# Setup installs the popular catalog entries and those Haskap's own agents need
# (harness.setup_sizes.popular); each other one is installed when the person wants it, from the Catalog's Install or when Haskap asks. A plan that uses an entry not installed here is
# recorded only once the person answered an install question about it (sets "install", the
# entry's id), worded here: "Godogen isn't installed yet (about 2.1 GB). Install it?" with
# "Install it" (the same install as the Catalog's, started at once; Haskap's next turn waits
# until it is installed, then plans with it) and "Plan with what's installed" (Haskap plans again without it), and the typed Other.
# An entry whose install is queued or under way needs no question.

# Returns: The listed entry ``entry_id`` (registry.Entry), or None.
def _entry(entry_id: str):
    from harness.entries import registry

    try:
        return registry.get(entry_id)
    except ValueError:
        return None


# What a saved key may be used for, as each of the key question's choices says it (kept with
# the key as its words: harness.runtime.run_keys).
KEY_USES = {"test": "A test or sandbox key: steps may use it for anything the plan needs.",
            "live": "A live key: use it only for what the plan's steps say, never to spend money "
                    "or change real data beyond that."}


# Returns: (the question about saved key ``name`` ({"question", "sets": "key_use", "key",
#   "options"}), ""), or (None, why it cannot be asked: no such key, or it says already).
def key_question(name: str) -> tuple[dict | None, str]:
    return _ASKS.key_question(name)


# Returns: (the install question about listed entry ``entry_id`` ({"question", "sets":
#   "install", "entry", "options"}), ""), or (None, why it cannot be asked: no such entry, or it
#   is installed or being installed already).
def install_question(entry_id: str) -> tuple[dict | None, str]:
    return _ASKS.install_question(entry_id)


# Returns: Why the plan ``steps`` of conversation ``doc`` may not be used as it is: for each
#   entry it names that is not installed here (nor being installed), that the person has not
#   been asked (with the question to ask), or that they chose to plan without it. [] when none.
def install_problems(doc: dict, steps: list[dict]) -> list[str]:
    return _ASKS.install_problems(doc, steps)


# Starts the install the person chose (``entry_id``) in conversation ``conv``: the same install
#   as the Catalog's (install_queue.request). Says so in the conversation as a system line.
# Returns: A line for Haskap's turn: that it is installed, or why it could not be (no room on
#   this computer, said with the numbers); "" when it is being installed (Haskap's turn waits
#   for it: wait_for_installs).
def _install_chosen(conv, entry_id: str) -> str:
    from harness.entries import install_queue

    status, job = install_queue.request(entry_id)
    name = job.get("name") or entry_id
    if status >= 400:
        # (Its English: the person's language is the Catalog card's, install_queue.)
        why = str(job.get("error_en") or job.get("error") or "it could not be installed")
        conv.add("system", f"{name} could not be installed: {why}" if not why.startswith(
            "Not enough") else why, install="failed")
        return (f"{entry_id} could not be installed: {why} Tell the person, and plan with "
                "entries that are installed.")
    if job.get("state") == "installed":
        return f"{entry_id} is installed: the plan may use it."
    conv.add("system", f"Installing {name}", install="started")
    return ""


# How often a turn waiting for installs looks at them, in seconds.
INSTALL_LOOK = 1.0


# Waits until each install of ``ids`` (entries the person chose to install) has ended, or
#   ``stop_ev`` is set, before conversation ``conv``'s turn sends anything: each shows as a step
#   of the turn ("Waiting for Godogen to install · 40%"), and no model is asked meanwhile. An
#   install that failed is said in the conversation as a system line. When all have ended the
#   wait is over (doc "install_wait" cleared); a turn stopped meanwhile waits again when retried.
# Returns: What the turn is told: each one installed (the plan may use it), or why it was not.
def wait_for_installs(conv, ids: list[str], stop_ev) -> str:
    from harness.entries import install_queue

    rec = activity.Recorder(conv.id, conv.root)
    left = {}
    for eid in dict.fromkeys(ids):
        e = _entry(eid)
        if e is not None:
            left[eid] = (e, rec.start("wait_install", {"entry": eid, "name": e.manifest.name}))
    notes = []
    while left:
        for eid, (e, a) in list(left.items()):
            st = install_queue.state_of(e)
            if st["state"] in install_queue.ACTIVE:
                pct = (st["job"] or {}).get("percent")
                with activity._MU:
                    a["meta"] = f"{pct}%" if isinstance(pct, int | float) else ""
                continue
            del left[eid]
            if st["installed"]:
                with activity._MU:
                    a["meta"] = ""
                rec.finish(a, "installed", False)
                notes.append(f"{eid} is installed now: propose the plan with it.")
                continue
            job = st["job"] or {}
            why = str(job.get("error_en") or job.get("error") or "its install stopped").strip()
            rec.finish(a, why, True)
            # (The installer's words often name it already: "Godogen could not be installed: ...")
            name = e.manifest.name
            conv.add("system", why if why.startswith(name) else f"{name} could not be installed: "
                                                                 f"{why}", install="failed")
            notes.append(f"The install of {eid} ended without it: {why} Tell the person, and "
                         "plan with entries that are installed.")
        if left and stop_ev.wait(INSTALL_LOOK):
            for _e, a in left.values():
                with activity._MU:
                    a.setdefault("noted", {})["state"] = "stopped"
                rec.finish(a, "", False)
            return ""
    with conv.mu:
        conv.doc.pop("install_wait", None)
    conv.save()
    return "\n".join(notes)


# Forgets the licence answer about ``entry`` remembered for the project of conversation ``cid``
#   (the plan card's Forget): the project's remembered answer, and this conversation's own
#   answer when it was the one remembered. The plan's Start then waits for the licence question
#   again, and Haskap asks it.
# Returns: The view.  Errors: AgentError when the conversation has no project or nothing is
#   remembered about ``entry`` for it.
def forget_licence(cid: str, entry: str, *, root: Path | None = None) -> dict:
    from harness.haskap_agents import licence_memory

    conv = _load(Planner, cid, root)
    entry = str(entry or "")
    path = conv.project()
    if not path or not entry:
        raise AgentError("this conversation has no project to forget a licence answer for")
    try:
        from harness.entries import registry

        # (Kept under the id it was given for, which the entry may have replaced since.)
        ids = (entry, *registry.formerly(entry))
        forgot = [i for i in ids if licence_memory.forget(path, i)]
    except OSError as exc:
        raise AgentError(f"the remembered answer could not be forgotten: {exc}") from exc
    with conv.mu:
        answers = (conv.doc.get("setup") or {}).get("licence_use") or {}
        for i in ids:
            mine = answers.get(i)
            if isinstance(mine, dict) and mine.get("remembered"):
                del answers[i]
                forgot.append(i)
    if not forgot:
        raise AgentError(f"nothing is remembered about {entry} for this project")
    conv.save()
    return conv.view()


# Gives step ``n`` of version ``version`` of crew conversation ``cid``'s plan to ``owner`` (a
#   step owner, harness.crews.planning: {"id", "name", "crew"[, "needs_install"]}) or to no one
#   (None: it runs on the host's Haskap), as a new version of the plan, so the yes the crew's
#   rule asks for is asked again and its workflow is the one that runs.
# Returns: The view.  Errors: AgentError when that version is not the current one, or the plan
#   has no step ``n``, or its workflow cannot be made.
def reown_step(cid: str, version: int, n: int, owner: dict | None, *,
               root: Path | None = None) -> dict:
    from harness.runtime.data_copy import deepcopy

    conv = _load(Planner, cid, root)
    with conv.mu:
        doc = conv.doc
        task = doc.get("task") or {}
        if not doc.get("plan") or int(task.get("version") or 0) != int(version):
            raise AgentError("That version of the plan is no longer the current one.")
        steps = deepcopy(doc["plan"])
        step = next((s for s in steps if s.get("n") == n), None)
        if step is None:
            raise AgentError(f"The plan has no step {n}.")
        # (Whom it was asked for before is no longer the story: the host chose.)
        step.pop("asked_for", None)
        if owner:
            # (A teammate's Haskap runs it on their own connection: no model of this one's.)
            step["owner"] = dict(owner)
            step.pop("model", None)
        else:
            step.pop("owner", None)
        brief = {k: deepcopy(task[k]) for k in ("title", "goal", "done_when",
                                                     "kill_criteria", "inputs",
                                                     "documentation_only") if k in task}
        try:
            wf, sha, why = checked(plan_to_workflow(brief, steps))
        except AgentError as exc:
            wf, sha, why = None, "", [str(exc)]
        if wf is None:
            raise AgentError("The plan does not make a workflow that way: " + "; ".join(why))
        now = _now()
        plan_versions.keep(doc, now)
        doc["plan_at"] = now
        doc["task"] = {**deepcopy(task), "version": int(version) + 1}
        doc["plan"] = steps
        doc.update(workflow=wf, workflow_sha256=sha, workflow_from="plan",
                   workflow_task_version=int(version) + 1, workflow_notes="")
        doc["state"] = "proposed"
    conv.save()
    return conv.view()


# Answers the open survey of ``cid``: one answer per question, each {"choice": i} (an option)
#   or {"other": text} (the person's own words). Each answer sets what its question says of
#   the run's setup (setup_of); the answers are posted as the person's message (each
#   question's answer, " · " between them) and Haskap's turn runs on them.
# Returns: The view.  Errors: AgentError when no survey waits or an answer is not one.
def answer_survey(cid: str, answers, *, root: Path | None = None, opener=None) -> dict:
    conv = _load(Planner, cid, root)
    s = conv.open_survey()
    if s is None:
        raise AgentError("no questions are waiting for answers")
    questions = s["questions"]
    got = _ASKS.answers_of(questions, answers)
    with conv.mu:
        s["answers"] = got
        _ASKS.keep_answers(conv.doc, questions, got)
    conv.person_says(" · ".join(a["label"] for a in got))
    notes, wait = [], []
    for q, a in zip(questions, got, strict=True):
        # (Being installed: Haskap's turn waits for it, before_turn, and is told how it did.)
        line, install = _ASKS.answered(q, a)
        line = line or (_install_chosen(conv, install) if install else "")
        if line:
            notes.append(line)
        elif install:
            wait.append(install)
    if wait:
        with conv.mu:
            conv.doc["install_wait"] = wait
    conv.save()
    return conv.run(_ASKS.answers_told(questions, got, notes), opener)


# Rejects the open survey of ``cid``: a system line says so ("User rejected the survey") and
#   Haskap's turn runs on it: it asks what was wrong (and may invite a guest to check what it
#   assumed).
# Returns: The view.  Errors: AgentError when no survey waits.
def reject_survey(cid: str, *, root: Path | None = None, opener=None) -> dict:
    conv = _load(Planner, cid, root)
    s = conv.open_survey()
    if s is None:
        raise AgentError("no questions are waiting for answers")
    with conv.mu:
        s["rejected"] = True
    conv.add("system", REJECTED)
    conv.save()
    return conv.run(f"[System] {REJECTED}. Ask the person, in a sentence, what was wrong: the "
                    "questions or the plan itself. You may invite a guest (invite_guest) to "
                    "check what you assumed.", opener)


# Sets ``key`` (tools.SETS) of the run's ``setup`` from an answer's ``value`` (and its label, for
#   the line the plan shows): model (route/model), machine ("local" or a machine's id), works_on,
#   memory ("on"/"off"), guests (ids, comma-separated, or "none"), max_usd
#   (US dollars; "80 cents", "80c" or "80¢" is $0.80); anything else (or a value that is not one) is kept as a note Haskap reads.
def _set(setup: dict, key: str, value: str, question: str, label: str) -> None:
    _FLOW.set(setup, key, value, question, label)


# Returns: The run setup of conversation view or record ``doc`` from its answers ({"model",
#   "second_model", "machine", "works_on", "memory", "guests", "max_usd", "words" (each
#   answer as the person gave it)}; only what was answered).
def setup_of(doc: dict) -> dict:
    return dict(doc.get("setup") or {})


# Returns: The modifiers Haskap attaches to a run of conversation ``doc``'s plan from its answers
#   and its plan (harness.host.modifiers: never stored on a saved workflow): with Spread models
#   on for the plan (harness.haskap_agents.spread.is_on: the plan card's switch), the reviewers spread
#   over other families and each step's model as
#   Spread picked it (on that step's node, found as a machine's is); a machine for each step the plan places on one (with what Haskap inferred
#   it needs), on that step's node of workflow ``wf`` (the plan's own steps in order when None;
#   for Haskap's own workflow, the node that runs the same entry; none when there is no such
#   node, so the step runs on this PC).
#   ``run_model`` the model the person chose for the run: a step Spread placed on a model of
#   that model's family runs on the person's model instead (the person's choice wins). A step
#   whose model the plan pinned (step_models) runs on it.
def modifiers_of(doc: dict, wf: dict | None = None, run_model: str = "") -> list[dict]:
    from harness.haskap_agents import spread

    return _FLOW.modifiers_of(doc, wf, run_model, spread.is_on(doc))


# Returns: The chip of each entry of ``doc``'s plan whose run has no limit of model requests by
#   the person's own choice (harness.runtime.request_limit); one for them all when they chose it
#   for every entry.
def no_request_limit(doc: dict) -> list[str]:
    return _SAID.no_request_limit(doc)


# Returns: The chips "Modifiers for this run" shows on the plan: each modifier in words, and
#   what else the answers set of how it runs (project memory, each guest, where it runs).
def chips_of(doc: dict) -> list[str]:
    from harness.haskap_agents import spread

    return _SAID.chips(doc, modifiers_of(doc), spread.is_on(doc))


# Runs again the turn of ``cid`` that did not finish (its "stop": a plan's usage limit, the
#   person's Stop, a failure), with its saved text; nothing is sent while the plan's limit
#   still stands (the stop is then kept, saying so).
# Returns: The view.  Errors: AgentError when no turn waits to be retried; as Conversation.run.
def retry(cid: str, *, root: Path | None = None, opener=None) -> dict:
    return _load(Planner, cid, root).retry(opener)


# Approves the larger budget for ``cid``, paused at its model requests, and retries its turn.
# Returns: The view.  Errors: AgentError when it is not paused there; as Conversation.run.
def approve_more(cid: str, *, root: Path | None = None, opener=None) -> dict:
    return _load(Planner, cid, root).approve_more(opener)


# Turns project memory on or off for conversation ``cid`` (``use``), from its next turn: its
#   session is ended, so the next one is opened with (or without) the memory and its tool.
# Returns: The view.  Errors: AgentError.
def set_memory(cid: str, use: bool, *, root: Path | None = None) -> dict:
    conv = _load(Planner, cid, root)
    with conv.mu:
        conv.doc["memory"] = bool(use)
    # (First its session, so that no turn under way is sent as it was before.)
    conv.close()
    conv.save()
    return conv.view()


# Adds Library items ``items`` (as harness.record.library_inputs.brief gives them) to what
#   conversation ``cid`` gives its next run (Planner.attach_library), by the person.
# Returns: The view.  Errors: AgentError.
def add_library(cid: str, items: list[dict], *, root: Path | None = None) -> dict:
    conv = _load(Planner, cid, root)
    conv.attach_library(items, by="person")
    return conv.view()


# Removes Library item ``item`` from what conversation ``cid`` gives its next run.
# Returns: The view.  Errors: AgentError, also when it does not hold the item.
def remove_library(cid: str, item: str, *, root: Path | None = None) -> dict:
    conv = _load(Planner, cid, root)
    if not conv.drop_library(str(item or "")):
        raise AgentError("this conversation does not hold that Library item")
    return conv.view()


# Returns: The view of ``cid``; without ``did`` its "activity" is left out.  Errors: AgentError.
def get(cid: str, *, root: Path | None = None, did: bool = True) -> dict:
    return _load(Planner, cid, root).view(did)


# Says on ``fw`` (the saved workflow a plan came from, or None) that the person deleted that
#   workflow since ("deleted"), and whether it waits in Trash ("in_trash").
def _workflow_gone(fw) -> None:
    if not isinstance(fw, dict):
        return
    with contextlib.suppress(Exception):
        from harness.record import saved_workflows

        fid = str(fw.get("id") or "")
        if saved_workflows.get(fid) is None:
            fw.update(deleted=True, in_trash=saved_workflows.in_trash(fid) is not None)


# Returns: The view of ``cid`` as it stood with version ``version`` of its plan, one Haskap has
#   replaced since (harness.haskap_agents.plan_versions), or None when that version is not kept.
#   Nothing starts from it: the conversation's plan stays its newest.
# Errors: AgentError.
def plan_version(cid: str, version: int, *, root: Path | None = None) -> dict | None:
    conv = _load(Planner, cid, root)
    v = conv.view()
    with conv.mu:
        out = plan_versions.as_of(v, conv.doc, version)
    if out is not None:
        _workflow_gone(out.get("from_workflow"))
        out["licence_remembered"] = []
        with contextlib.suppress(Exception):
            out["licence_remembered"] = licence_remembered(out)
    return out


# Moves conversation ``cid`` to the model chosen in the composer's picker: ``connection``
#   ("route/model") and its reasoning ``effort`` ("" for the client's default).
# Returns: The conversation's view.  Errors: AgentError; hosting.HostUnavailable.
def set_model(cid: str, connection: str, effort: str = "", *, root: Path | None = None) -> dict:
    from harness.haskap_agents import spread

    conv = _load(Planner, cid, root)
    before = conv.doc.get("connection")
    conv.set_model(connection, effort)
    if before != connection and spread.anyone(conv.doc):
        # Haskap's model changed: when any agent here spreads, everyone picks again.
        for line in spread.repick(conv):
            conv.add("system", line)
        conv.save()
    return conv.view()


# Returns: Every conversation with Haskap, newest first.
def listing(*, root: Path | None = None) -> list[dict]:
    return _listing("planner", root)


# Ends the session of ``cid`` in this process (its record stays).
def close(cid: str, *, root: Path | None = None) -> None:
    _load(Planner, cid, root).close()
