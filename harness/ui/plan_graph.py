# harness/ui/plan_graph.py
# Purpose: The graph a Haskap plan's workflow is drawn as (page/graph.js draws it): one card for each
#   step (what it does, who does it and how long it should take), and "flow", the order they stand in:
#   one after another, at the same time, inside a step that leads the work, and an entry's own steps, for
#   its card to be opened to in place. Everything else a
#   step says is in the panel its card opens: the entry's version and licence, its own steps, what it
#   takes, where it goes back to and how many times at most. A step given items from the person's
#   Library names each in its Takes ("report.pdf from your Library"; harness.record.library_inputs).
#   A step done by one of the person's saved agents names it; one deleted, turned off or without the
#   version it pins says "Your agent · missing", blocked, with why (harness.host.saved_agents.problem).
#   A step two agents try at the same time (harness.host.race) is a step with work inside it: its card says
#   that two agents try it, its two attempts stand side by side in it, each with its agent and model (and
#   the team it leads), and in a run whose work went on and which is kept ("races": harness.ui.race_view).
#   In a run, what was sent back, and in which round each step is.
# Used by: harness.ui.plan_runs, harness.ui.agents_page, harness.ui.saved_workflow_routes (a
#   workflow's "graph"), harness.ui.host_runs (a run's, live; routes_of, its routes),
#   harness.haskap_agents.workflow_recipes (routes_of), tests/ui/test_plan_graph.py,
#   tests/ui/test_graph_overlaps_ui.py.
#
# The graph: {"run_id", "version", "run", "nodes", "flow", "sent_back"}.
#   A node: {"id" ("wf:<step>"; wf:uses, wf:out), "kind" (agent | check | human | io), "label", "who",
#     "state", "seconds" (expected; None unknown), "machine" (its name when it is not this PC or its
#     route's), "round" (2 and on: this step works again), "line" (more on what it is, in its panel),
#     "assignment", "credit", "own" ([{"id", "label", "line", "state"}], the entry's own steps), "inside"
#     ({"nodes", "flow"}: those steps as harness.entries.entry_graph draws them, for an entry with several;
#     a node's id "own:<id of its own>", its state in "own"),
#     "takes", "stops", "goes_back" ([{"to", "words"}]), "only" (when it runs, for a step that does not always), "saved_agent",
#     "race" (of a step two agents try: {"words" (why one's work went on)}), "attempt" (of one of its two
#     attempts: harness.ui.race_view.of_run's, with "step", "visit" and "decided"), "mark" (a short word on
#     how it did), "won" (once one went on: whether this one did)}.
#   The flow is a list of: {"card": node id}; {"fork": node id, "parts", "join" (whether its card says
#     something: the routes' work is being brought together, or could not be)}; {"lead": node id, "parts"}
#     (a card with work inside it; "how": "uses" where they are its tools, not a team it leads). A part:
#     {"id", "label", "machine", "state", "flow"}.
#   "sent_back": [{"from", "to"}] (node ids), what a run did go back, the latest last.

from __future__ import annotations

from harness.platform import native
from harness.ui.words import _WORDS, N_, tr

# What a graph is said with (harness/platform/shared/native/src/ui/plan_graph.rs says which sentence where).
WORDS = {
    # The words on a move: the outcomes it is taken on, and how many times at most.
    "when_passed": N_("If it passes"),
    "when_failed": N_("If it fails"),
    "when_accept": N_("If you accept"),
    "when_revise": N_("If you ask for changes"),
    "when_reject": N_("If you reject"),
    "when_stopped": N_("If it is stopped"),
    "when_cannot_verify": N_("If it cannot be checked"),
    "or": N_("{first} or {then}"),
    "when_most_one": N_("{when}, at most {n} time"),
    "when_most": N_("{when}, at most {n} times"),
    "most_one": N_("at most {n} time"),
    "most": N_("at most {n} times"),
    # What a step is called that has no name of its own (harness.ui.go_back.name_of).
    "decision": N_("Your decision"),
    "checks": N_("Haskap's checks"),
    "the_routes": N_("the routes {names}"),
    "and": N_("{items} and {last}"),
    # The cards.
    "a_check": N_("checks{#what the entry's step does}"),
    "unmodified": N_("run unmodified"),
    "extracted": N_("{entry}'s agent {agent}"),
    "checked": N_("Results checked"),
    "checked_line": N_("Haskap's checks of what the steps made"),
    "together": N_("Work brought together"),
    "together_line": N_("One route after another"),
    "asked_for": N_("Is this what you asked for?"),
    "leads": N_("{agent} leads a team of {n}"),
    "two_try": N_("Two agents try it"),
    "another_model": N_("Another model"),
    "your_request": N_("Your request"),
    "from_conversation": N_("From your conversation"),
    "deliverables": N_("Deliverables"),
    "for_decision": N_("Checked, for your decision"),
    "running": N_("Running"),
    "planned": N_("Planned"),
}

_NATIVE = native.part("plan_graph")
_GRAPHS = _NATIVE.Graphs(native.part("words").Sentences(WORDS, _WORDS))

# name_of(n) -> str. Returns: What step ``n`` (a node of a plan, as data) is called: its title, else the first words
#   of what it does, else who does it.
name_of = _GRAPHS.name_of

# routes_of(wf) -> list[dict]. Returns: The routes of workflow ``wf``, and the members of the teams its agents
#   lead, outermost first: [{"id" ("rt:<node>/<route>"), "node", "route", "label", "machine", "depth" (0
#   for one in no other), "lead" (whether ``node`` is an agent that leads it), "nodes" (the ids of its steps,
#   those of the routes nested in it too)}]; [] for a workflow that does not parse. Kept for the workflows
#   asked about last (_routes_read reads another).
routes_of = _NATIVE.routes_of


# Returns: routes_of(wf), read from the workflow.
def _routes_read(wf: dict) -> list[dict]:
    from harness.host import workflow as hw

    try:
        parsed = hw.HostWorkflow.model_validate(wf)
    except ValueError:
        return []
    under = hw.routes_of(parsed)
    out = []
    for n in parsed.nodes:
        for r in hw.parts_of(n):
            out.append({"id": f"rt:{n.id}/{r.id}", "node": n.id, "route": r.id,
                        "label": r.title or r.id, "machine": r.machine or "",
                        "depth": len(under.get(n.id, ())), "lead": n.type == "agent",
                        "nodes": hw.route_nodes(parsed, r.start)})
    return sorted(out, key=lambda r: r["depth"])


# Returns: Machine ``machine`` as a step or a route names it: its label in Settings, Machines; ""
#   for this PC and for none named.
def _machine_label(machine: str) -> str:
    if machine in ("", "local"):
        return ""
    from harness.machines import registry

    try:
        return str(registry.get(machine).get("label") or machine)
    except registry.MachineError:
        return machine


# Returns: The entry's own graph object for entry point ``point`` (harness.entries.entry_graph),
#   or None when it has none drawn.
def _entry_graph(entry: str, point: str):
    from harness.entries import entry_graph, registry

    e = registry.get(entry)
    if e is None or e.manifest.graph is None:
        return None, e
    try:
        return entry_graph.graph_object(e.manifest, point or ""), e
    except KeyError:
        return None, e


# Returns: The card fields of a step done by the person's saved agent ``ref`` ({"id", "version",
#   "name"}) in node ``n``: what it does, and the agent; for one a step cannot use now
#   (harness.host.saved_agents.problem: deleted, that version gone, turned off), "Your agent ·
#   missing", the blocked state and why, in the person's words.
def _saved_agent_card(ref: dict, n: dict) -> dict:
    from harness.host import saved_agents

    name = str(ref.get("name") or n.get("label") or tr("Your agent"))
    version = int(ref.get("version") or 0)
    why = saved_agents.problem(str(ref.get("id") or ""), version, name)
    title = str(n.get("title") or "")
    out = {"label": title or name, "who": name if title else tr("Your agent"),
           "line": tr("Your agent, version {n}", n=version) if version else tr("Your agent"),
           "saved_agent": {"id": str(ref.get("id") or ""), "version": version, "name": name,
                           **({"missing": why} if why else {})}}
    if why:
        out.update(who=tr("Your agent · missing"), state="blocked", detail=why, result=tr("Missing"))
    return out


# Returns: ([{"from", "to"}] (step ids), what the run with records ``rows`` of workflow ``wf`` sent back, the
#   latest last; the ids of the steps it is to do again and has not begun again yet).
def sent_back(wf: dict, rows: list[dict]) -> tuple[list[dict], set[str]]:
    return _GRAPHS.sent_back(wf, rows)


# Returns: The graph of host workflow ``wf`` (haskap-host/1, as data) for graph.js (see the header),
#   planned; ``states`` ({node id: state}, a live run's) are its steps', ``route_states`` ({(routes
#   node id, route id): state}) its routes', and ``seconds`` ({node id: seconds}) how long each step should
#   take, by default what Haskap knows of them without your past runs; ``modifiers`` (the plan's or the
#   run's: [{"kind", "step", "settings"}]) put a step on a machine; ``races`` (harness.ui.race_view.of_run)
#   is what came of its steps two agents try, and ``model`` the model steps with none of their own run on.
def of_workflow(wf: dict, states: dict | None = None, route_states: dict | None = None,
                seconds: dict | None = None, modifiers: list[dict] | None = None,
                races: dict | None = None, model: str = "") -> dict:
    if seconds is None:
        from harness.host import step_time

        known = step_time.of_workflow(wf, None) or {}
        seconds = {k: v["seconds"] for k, v in (known.get("steps") or {}).items()}
    return _GRAPHS.of_workflow(wf, states or {}, route_states, seconds, modifiers or [], races or {}, model)
